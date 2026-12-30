"""
CRUD y consultas sobre los canales trackeados (dim_channels) y sus
snapshots diarios (fact_channel_metrics_daily), más el catálogo de tipos
de canal (`channel_types`, ver `/api/v1/catalog/*`). Capa fina sobre
SQLAlchemy que usan tanto los endpoints de `/api/v1/tracking/*` y
`/api/v1/catalog/*` como el worker diario.
"""
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ChannelTypeInUseError, ChannelTypeNotFoundError, DuplicateChannelTypeError
from app.db.models import ChannelMetricSnapshot, ChannelType, TrackedChannel
from app.models.domain import Platform
from app.models.schemas import UnifiedChannel
from app.services.orchestrator import category_label, discover_by_category_unified, enrich_engagement

logger = logging.getLogger("channel_analytics.tracking")


def slugify(name: str) -> str:
    """Slug simple (minúsculas, sin acentos, guiones) para `ChannelType.slug`."""
    normalized = (
        name.lower()
        .replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u").replace("ñ", "n")
    )
    slug = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")
    return slug or "tipo"


async def list_tracked(session: AsyncSession, active_only: bool = True) -> list[TrackedChannel]:
    stmt = select(TrackedChannel)
    if active_only:
        stmt = stmt.where(TrackedChannel.active.is_(True))
    stmt = stmt.order_by(TrackedChannel.created_at)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def get_tracked(session: AsyncSession, tracked_id: int) -> TrackedChannel | None:
    return await session.get(TrackedChannel, tracked_id)


async def find_by_platform_native_id(session: AsyncSession, platform: Platform, native_id: str) -> TrackedChannel | None:
    stmt = select(TrackedChannel).where(
        TrackedChannel.platform == platform.value if hasattr(platform, "value") else platform,
        TrackedChannel.native_id == native_id,
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def create_tracked(
    session: AsyncSession,
    platform: Platform,
    native_id: str,
    handle: str | None,
    label: str | None,
    name: str | None,
    url: str | None,
    channel_type_id: int | None = None,
) -> TrackedChannel:
    existing = await find_by_platform_native_id(session, platform, native_id)
    if existing is not None:
        # Reactivar si estaba dado de baja, y refrescar metadatos livianos.
        existing.active = True
        existing.handle = handle or existing.handle
        existing.label = label or existing.label
        existing.name = name or existing.name
        existing.url = url or existing.url
        existing.channel_type_id = channel_type_id or existing.channel_type_id
        await session.commit()
        await session.refresh(existing)
        return existing

    platform_value = platform.value if hasattr(platform, "value") else platform
    tracked = TrackedChannel(
        platform=platform_value, native_id=native_id, handle=handle, label=label, name=name, url=url, active=True,
        channel_type_id=channel_type_id,
    )
    session.add(tracked)
    await session.commit()
    await session.refresh(tracked)
    return tracked


async def set_channel_type(session: AsyncSession, tracked_id: int, channel_type_id: int | None) -> TrackedChannel | None:
    """Asigna (o quita, con `channel_type_id=None`) el tipo de canal de un canal ya trackeado."""
    tracked = await session.get(TrackedChannel, tracked_id)
    if tracked is None:
        return None
    tracked.channel_type_id = channel_type_id
    await session.commit()
    await session.refresh(tracked)
    return tracked


async def deactivate_tracked(session: AsyncSession, tracked_id: int) -> bool:
    tracked = await session.get(TrackedChannel, tracked_id)
    if tracked is None:
        return False
    tracked.active = False
    await session.commit()
    return True


async def latest_snapshot(session: AsyncSession, tracked_id: int) -> ChannelMetricSnapshot | None:
    stmt = (
        select(ChannelMetricSnapshot)
        .where(ChannelMetricSnapshot.tracked_channel_id == tracked_id)
        .order_by(ChannelMetricSnapshot.snapshot_date.desc())
        .limit(1)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


# SQLite admite hasta ~32k parámetros por consulta; con lotes de 500 sobra en cualquier motor.
_IN_CHUNK = 500


async def latest_snapshots_by_channel(
    session: AsyncSession, tracked_ids: list[int],
) -> dict[int, ChannelMetricSnapshot]:
    """La foto más reciente de cada canal, en pocas consultas (una por lote de `_IN_CHUNK` ids)
    en vez de una por canal: es lo que usa el listado de canales del dashboard."""
    found: dict[int, ChannelMetricSnapshot] = {}
    for i in range(0, len(tracked_ids), _IN_CHUNK):
        chunk = tracked_ids[i:i + _IN_CHUNK]
        newest = (
            select(
                ChannelMetricSnapshot.tracked_channel_id.label("tid"),
                func.max(ChannelMetricSnapshot.snapshot_date).label("newest"),
            )
            .where(ChannelMetricSnapshot.tracked_channel_id.in_(chunk))
            .group_by(ChannelMetricSnapshot.tracked_channel_id)
            .subquery()
        )
        stmt = select(ChannelMetricSnapshot).join(
            newest,
            (ChannelMetricSnapshot.tracked_channel_id == newest.c.tid)
            & (ChannelMetricSnapshot.snapshot_date == newest.c.newest),
        )
        for snap in (await session.execute(stmt)).scalars():
            found[snap.tracked_channel_id] = snap
    return found


async def snapshot_history(session: AsyncSession, tracked_id: int, days: int = 30) -> list[ChannelMetricSnapshot]:
    since = date.today() - timedelta(days=days)
    stmt = (
        select(ChannelMetricSnapshot)
        .where(ChannelMetricSnapshot.tracked_channel_id == tracked_id, ChannelMetricSnapshot.snapshot_date >= since)
        .order_by(ChannelMetricSnapshot.snapshot_date)
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def _write_snapshots(
    session: AsyncSession, items: list[tuple[int, UnifiedChannel]], snap_date: date,
) -> list[tuple[ChannelMetricSnapshot, bool]]:
    """Crea o actualiza las fotos de `items` en una sola transacción. No atrapa errores."""
    ids = [tracked_id for tracked_id, _ in items]
    tracked_by_id = {
        t.id: t for t in (await session.execute(select(TrackedChannel).where(TrackedChannel.id.in_(ids)))).scalars()
    }
    existing_stmt = select(ChannelMetricSnapshot).where(
        ChannelMetricSnapshot.tracked_channel_id.in_(ids), ChannelMetricSnapshot.snapshot_date == snap_date,
    )
    by_id = {s.tracked_channel_id: s for s in (await session.execute(existing_stmt)).scalars()}

    written: list[tuple[ChannelMetricSnapshot, bool]] = []
    for tracked_id, channel in items:
        tracked = tracked_by_id.get(tracked_id)
        if tracked is not None:
            # Viajan en la misma respuesta de la API: se refrescan en cada foto, sin cuota extra (las
            # políticas de YouTube piden no guardar un nombre más de 30 días sin refrescarlo). Un
            # canal que deja de declarar país conserva el último conocido.
            tracked.country = channel.country or tracked.country
            tracked.name = channel.name or tracked.name
            tracked.handle = channel.handle or tracked.handle

        snapshot = by_id.get(tracked_id)
        created = snapshot is None
        if created:
            snapshot = ChannelMetricSnapshot(tracked_channel_id=tracked_id, snapshot_date=snap_date)
            session.add(snapshot)
            by_id[tracked_id] = snapshot
        snapshot.followers = channel.followers
        snapshot.total_views = channel.total_views
        snapshot.total_posts = channel.total_posts
        measured = bool(channel.engagement_videos_sampled or channel.normalized_er or channel.raw_interactions)
        if created or measured or not snapshot.has_engagement:
            # Si ahora no se pudo medir la interacción, no se pisa la que ya se midió hoy.
            snapshot.raw_interactions = channel.raw_interactions
            snapshot.normalized_er = channel.normalized_er
            snapshot.engagement_videos_sampled = channel.engagement_videos_sampled
        snapshot.tier = channel.tier if isinstance(channel.tier, str) else channel.tier.value
        snapshot.fetched_at = datetime.utcnow()
        written.append((snapshot, created))
    await session.commit()
    return written


async def upsert_snapshot_from_channel(
    session: AsyncSession, tracked_channel_id: int, channel: UnifiedChannel, snapshot_date: date | None = None,
) -> tuple[ChannelMetricSnapshot, bool]:
    """
    Guarda un snapshot para hoy (o `snapshot_date`) a partir de un
    `UnifiedChannel` ya normalizado. Idempotente: si ya existe un snapshot
    para ese canal+día, lo actualiza en vez de duplicarlo — así correr el
    job dos veces el mismo día (p. ej. a mano, para probar) es seguro.
    """
    return (await _write_snapshots(session, [(tracked_channel_id, channel)], snapshot_date or date.today()))[0]


@dataclass
class SaveSnapshotsResult:
    created: int = 0
    updated: int = 0
    errors: list[tuple[int, str]] = field(default_factory=list)  # (tracked_id, detalle)


_SAVE_CHUNK = 200


async def save_snapshots(
    session: AsyncSession, items: list[tuple[int, UnifiedChannel]], snapshot_date: date | None = None,
) -> SaveSnapshotsResult:
    """
    Guarda muchas fotos en lotes de `_SAVE_CHUNK`, una transacción por lote. Si un lote falla se
    deshace y se guarda canal por canal, así solo se pierden los que tienen el problema.

    El rollback vence los objetos cargados en `session`: no reusarlos después de llamar a esto.
    """
    snap_date = snapshot_date or date.today()
    result = SaveSnapshotsResult()

    def count(written: list[tuple[ChannelMetricSnapshot, bool]]) -> None:
        created = sum(1 for _, was_created in written if was_created)
        result.created += created
        result.updated += len(written) - created

    for i in range(0, len(items), _SAVE_CHUNK):
        chunk = items[i:i + _SAVE_CHUNK]
        try:
            count(await _write_snapshots(session, chunk, snap_date))
        except Exception as exc:  # noqa: BLE001 - se reintenta canal por canal
            await session.rollback()
            logger.warning("Falló el guardado de un lote de %s fotos, se reintenta de a una: %s", len(chunk), exc)
            for item in chunk:
                try:
                    count(await _write_snapshots(session, [item], snap_date))
                except Exception as item_exc:  # noqa: BLE001 - reportar y seguir con los demás
                    await session.rollback()
                    result.errors.append((item[0], str(item_exc)))
        session.expunge_all()  # 2.000 canales: no acumular los objetos ya guardados
    return result


async def delete_snapshots_older_than(session: AsyncSession, days: int, today: date | None = None) -> int:
    """Borra las fotos de más de `days` días (ver `SNAPSHOT_RETENTION_DAYS`). Devuelve cuántas."""
    limit = (today or date.today()) - timedelta(days=days)
    result = await session.execute(delete(ChannelMetricSnapshot).where(ChannelMetricSnapshot.snapshot_date < limit))
    await session.commit()
    return result.rowcount


# ─────────────────────────────────────────────────────────────────────────
# Catálogo de canales: tipos de canal (YouTube + propios) y cantidades
# ─────────────────────────────────────────────────────────────────────────

async def list_channel_types(session: AsyncSession) -> list[ChannelType]:
    stmt = select(ChannelType).order_by(ChannelType.is_custom, ChannelType.name)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def get_channel_type(session: AsyncSession, type_id: int) -> ChannelType | None:
    return await session.get(ChannelType, type_id)


async def find_channel_type_by_name(session: AsyncSession, name: str) -> ChannelType | None:
    """Busca un tipo de canal por nombre, sin distinguir mayúsculas/minúsculas."""
    stmt = select(ChannelType).where(func.lower(ChannelType.name) == name.strip().lower())
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def _free_slug(session: AsyncSession, name: str) -> str:
    """`slugify(name)`, numerado si ya lo usa otro tipo: "C++" y "C#" dan el mismo."""
    base = slug = slugify(name)
    number = 1
    while (await session.execute(select(ChannelType.id).where(ChannelType.slug == slug))).first() is not None:
        number += 1
        slug = f"{base}-{number}"
    return slug


async def create_channel_type(session: AsyncSession, name: str, description: str | None = None) -> ChannelType:
    """
    Crea un tipo de canal propio (`is_custom=True`). Usado por
    `POST /api/v1/catalog/types` — a diferencia de
    `get_or_create_channel_type_by_name`, rechaza duplicados en vez de
    reusar el existente, porque acá el usuario está creando un tipo a
    propósito y un 409 avisa antes de que crea que hizo uno nuevo.
    """
    name = name.strip()
    if await find_channel_type_by_name(session, name) is not None:
        raise DuplicateChannelTypeError(name)
    channel_type = ChannelType(name=name, slug=await _free_slug(session, name), description=description, is_custom=True)
    session.add(channel_type)
    await session.commit()
    await session.refresh(channel_type)
    return channel_type


async def get_or_create_channel_type_by_name(session: AsyncSession, name: str) -> ChannelType:
    """
    Variante "silenciosa" de `create_channel_type`: reusa el tipo si ya
    existe (comparación case-insensitive) o lo crea de una si no. Pensada
    para `TrackedChannelCreate.channel_type_name` — el flujo de "+ Seguir"
    desde "Por categoría" ya conoce el nombre de la categoría de YouTube y
    no debería fallar con un 409 solo porque otro canal ya la usó antes.
    """
    existing = await find_channel_type_by_name(session, name)
    if existing is not None:
        return existing
    name = name.strip()
    channel_type = ChannelType(name=name, slug=await _free_slug(session, name), is_custom=True)
    session.add(channel_type)
    await session.commit()
    await session.refresh(channel_type)
    return channel_type


async def delete_channel_type(session: AsyncSession, type_id: int) -> None:
    """
    Borra un tipo de canal. Falla con `ChannelTypeNotFoundError` si no
    existe, o con `ChannelTypeInUseError` si algún canal trackeado
    todavía lo tiene asignado (hay que reasignarlo primero) — evita dejar
    canales apuntando a un `channel_type_id` fantasma.
    """
    channel_type = await session.get(ChannelType, type_id)
    if channel_type is None:
        raise ChannelTypeNotFoundError(type_id)

    count_stmt = select(func.count()).select_from(TrackedChannel).where(TrackedChannel.channel_type_id == type_id)
    in_use = (await session.execute(count_stmt)).scalar_one()
    if in_use > 0:
        raise ChannelTypeInUseError(type_id, in_use)

    await session.delete(channel_type)
    await session.commit()


async def catalog_summary(session: AsyncSession) -> dict:
    """
    Cantidad de canales trackeados ACTIVOS por tipo de canal — la vista de
    "cantidades" del catálogo (pestaña "Catálogo" del dashboard). Los
    inactivos (dados de baja) no se cuentan, igual que en `/tracking/channels`
    sin `include_inactive`. Un canal sin `channel_type_id` cae en el bucket
    "sin tipo" (`channel_type=None` en `ChannelTypeCount`).
    """
    types = await list_channel_types(session)

    count_stmt = (
        select(TrackedChannel.channel_type_id, func.count())
        .where(TrackedChannel.active.is_(True))
        .group_by(TrackedChannel.channel_type_id)
    )
    counts_by_id: dict[int | None, int] = dict((await session.execute(count_stmt)).all())

    by_type = [
        {"channel_type": ct, "channel_count": counts_by_id.get(ct.id, 0)}
        for ct in types
    ]
    unassigned_count = counts_by_id.get(None, 0)
    if unassigned_count:
        by_type.append({"channel_type": None, "channel_count": unassigned_count})
    by_type.sort(key=lambda row: row["channel_count"], reverse=True)

    total = sum(row["channel_count"] for row in by_type)
    return {"total": total, "by_type": by_type}


NO_COUNTRY = "none"


# País con el que se agrupa y filtra: el declarado y, si el canal no declara, el estimado.
EFFECTIVE_COUNTRY = func.coalesce(TrackedChannel.country, TrackedChannel.country_estimated)


def _country_filter(country: str | None):
    """Condición sobre el país (declarado o, si no hay, estimado): None = sin filtro, "none" = sin
    país declarado ni estimado."""
    if country is None:
        return TrackedChannel.active.is_(True)
    if country == NO_COUNTRY:
        return EFFECTIVE_COUNTRY.is_(None)
    return EFFECTIVE_COUNTRY == country.upper()


async def stock_by_country(session: AsyncSession) -> list[dict]:
    """Canales ACTIVOS por país (declarado o estimado), de mayor a menor; los sin país van al
    final. `estimated_count` dice cuántos de cada país son estimados y no declarados."""
    estimated = (TrackedChannel.country.is_(None) & TrackedChannel.country_estimated.is_not(None))
    stmt = (
        select(EFFECTIVE_COUNTRY, func.count(), func.sum(case((estimated, 1), else_=0)))
        .where(TrackedChannel.active.is_(True))
        .group_by(EFFECTIVE_COUNTRY)
    )
    rows = [
        {"country": country, "channel_count": count, "estimated_count": int(est or 0)}
        for country, count, est in (await session.execute(stmt)).all()
    ]
    rows.sort(key=lambda r: (r["country"] is None, -r["channel_count"], r["country"] or ""))
    return rows


async def catalog_stock(
    session: AsyncSession, days: int = 14, today: date | None = None, country: str | None = None,
) -> dict:
    """
    Stock de canales ACTIVOS por tipo de canal y cuántos de ellos tienen foto (snapshot) en cada
    uno de los últimos `days` días calendario — la pestaña "Actualización" del dashboard. Los días
    sin corrida del job aparecen con 0 a propósito: el hueco es justamente lo que hay que ver.

    `country` filtra todo por país declarado o, si el canal no declara, estimado ("AR", o
    "none" para los que no tienen ninguno de los dos);
    `by_country` se calcula siempre sobre todos los canales, para poder comparar.

    `today` usa `date.today()` por default, igual que `upsert_snapshot_from_channel` al fechar las
    fotos, para que "hoy" signifique lo mismo en los dos lados.
    """
    today = today or date.today()
    dates = [today - timedelta(days=offset) for offset in range(days)]
    window_start = dates[-1]
    in_country = _country_filter(country)

    types = await list_channel_types(session)
    type_counts_stmt = (
        select(TrackedChannel.channel_type_id, func.count())
        .where(TrackedChannel.active.is_(True), in_country)
        .group_by(TrackedChannel.channel_type_id)
    )
    counts_by_type: dict[int | None, int] = dict((await session.execute(type_counts_stmt)).all())
    types_by_id = {t.id: t for t in types}
    by_type = sorted(
        ({"channel_type": types_by_id.get(type_id), "channel_count": n} for type_id, n in counts_by_type.items()),
        key=lambda r: r["channel_count"], reverse=True,
    )

    active_snapshots = (
        select(TrackedChannel.channel_type_id, ChannelMetricSnapshot.snapshot_date)
        .join(ChannelMetricSnapshot, ChannelMetricSnapshot.tracked_channel_id == TrackedChannel.id)
        .where(TrackedChannel.active.is_(True), in_country)
        .subquery()
    )
    window_stmt = (
        select(active_snapshots.c.channel_type_id, active_snapshots.c.snapshot_date, func.count())
        .where(active_snapshots.c.snapshot_date >= window_start, active_snapshots.c.snapshot_date <= today)
        .group_by(active_snapshots.c.channel_type_id, active_snapshots.c.snapshot_date)
    )
    counts: dict[tuple[int | None, date], int] = {
        (type_id, snap_date): count for type_id, snap_date, count in (await session.execute(window_stmt)).all()
    }
    last_stmt = (
        select(active_snapshots.c.channel_type_id, func.max(active_snapshots.c.snapshot_date))
        .group_by(active_snapshots.c.channel_type_id)
    )
    last_by_type: dict[int | None, date] = dict((await session.execute(last_stmt)).all())

    last_fetched_stmt = (
        select(func.max(ChannelMetricSnapshot.fetched_at))
        .join(TrackedChannel, ChannelMetricSnapshot.tracked_channel_id == TrackedChannel.id)
        .where(TrackedChannel.active.is_(True), in_country)
    )
    last_fetched_at = (await session.execute(last_fetched_stmt)).scalar_one_or_none()

    rows = []
    for row in by_type:
        channel_type = row["channel_type"]
        type_id = channel_type.id if channel_type else None
        rows.append({
            "channel_type": channel_type,
            "channel_count": row["channel_count"],
            "last_snapshot_date": last_by_type.get(type_id),
            "snapshots_by_date": [counts.get((type_id, d), 0) for d in dates],
        })

    last_dates = [d for d in last_by_type.values() if d is not None]
    latest = max(last_dates) if last_dates else None
    latest_count = 0
    if latest is not None:
        latest_count_stmt = select(func.count()).select_from(active_snapshots).where(
            active_snapshots.c.snapshot_date == latest
        )
        latest_count = (await session.execute(latest_count_stmt)).scalar_one()
    return {
        "country_filter": country.upper() if country and country != NO_COUNTRY else country,
        "by_country": await stock_by_country(session),
        "total": sum(r["channel_count"] for r in rows),
        "dates": dates,
        "rows": rows,
        "totals_by_date": [sum(r["snapshots_by_date"][i] for r in rows) for i in range(len(dates))],
        "latest_snapshot_date": latest,
        # Independiente de la ventana: la última foto puede ser más vieja que `days`.
        "latest_snapshot_count": latest_count,
        "days_since_last_snapshot": (today - latest).days if latest else None,
        "last_fetched_at": last_fetched_at,
    }


# ─────────────────────────────────────────────────────────────────────────
# País estimado de los canales que no declaran país
# ─────────────────────────────────────────────────────────────────────────

def pick_estimated_country(regions: Counter | None) -> str | None:
    """El país de tendencias con MÁS videos del canal; empate o sin datos = None (no se adivina)."""
    if not regions:
        return None
    ranked = regions.most_common(2)
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None
    return ranked[0][0]


@dataclass
class EstimateCountriesResult:
    candidates: int  # activos de YouTube sin país declarado ni estimado
    estimated: int
    by_country: Counter = field(default_factory=Counter)


async def estimate_missing_countries(session: AsyncSession) -> EstimateCountriesResult:
    """
    Completa `country_estimated` de los canales activos de YouTube que no declaran país (y no
    tienen estimación todavía) con el país de las tendencias donde más aparecen sus videos
    (`YouTubeCollector.trending_regions_by_channel`, 15 categorías × `DISCOVER_REGION_CODES`).
    Un canal que hoy no está en tendencias, o que empata entre países, queda sin estimar y se
    vuelve a intentar en la próxima corrida. Nunca toca `country` (el dato declarado).
    Si no hay candidatos no consulta la API.
    """
    from app.services.collectors.youtube import YouTubeCollector

    stmt = select(TrackedChannel).where(
        TrackedChannel.active.is_(True), TrackedChannel.platform == Platform.YOUTUBE.value,
        TrackedChannel.country.is_(None), TrackedChannel.country_estimated.is_(None),
    )
    candidates = list((await session.execute(stmt)).scalars())
    result = EstimateCountriesResult(candidates=len(candidates), estimated=0)
    if not candidates:
        return result
    regions_by_channel = await YouTubeCollector().trending_regions_by_channel()
    for tracked in candidates:
        country = pick_estimated_country(regions_by_channel.get(tracked.native_id))
        if country:
            tracked.country_estimated = country
            result.estimated += 1
            result.by_country[country] += 1
    await session.commit()
    return result


# ─────────────────────────────────────────────────────────────────────────
# Descubrimiento + alta masiva de canales (manual vía endpoint, o
# automática vía el job de `core/scheduler.py` — ver `ENABLE_AUTO_DISCOVERY`)
# ─────────────────────────────────────────────────────────────────────────

@dataclass
class DiscoverAndTrackCategoryResult:
    platform: Platform
    category: str
    label: str
    channels_found: int
    channels_tracked: int


@dataclass
class DiscoverAndTrackResult:
    total_limit: int
    total_tracked: int
    platforms: list[Platform] = field(default_factory=list)
    by_category: list[DiscoverAndTrackCategoryResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


async def discover_and_track_channels(
    session: AsyncSession, platform: Platform, total_limit: int, sort_by: str = "followers",
    only_new: bool = False,
) -> DiscoverAndTrackResult:
    """
    Descubre canales reales de todos los temas/categorías (mismo camino que
    `GET /channels/discover/by-category`: trending real si hay
    `YOUTUBE_API_KEY`, mock determinístico si no) y los agrega al
    seguimiento diario hasta `total_limit`, repartidos en ROUND-ROBIN entre
    categorías/temas — así una categoría grande (música, gaming) no agota
    sola todo el cupo. Cada canal queda con su tipo de canal (catálogo)
    asignado según la categoría en la que se descubrió. Un canal que ya
    estaba trackeado no se duplica (`create_tracked` hace upsert por
    `native_id`).

    `only_new=True` (lo usa la búsqueda semanal de `scripts/levantar_canales.py`):
    se saltean los canales que ya están en la base, activos o dados de baja, así
    `total_limit` cuenta solo canales NUEVOS y un canal que se dio de baja a
    propósito no se reactiva solo.

    Lógica compartida entre `POST /api/v1/tracking/discover-and-track`
    (disparo manual, ver `app/api/v1/endpoints/tracking.py`) y el job
    automático de descubrimiento (`app/core/scheduler.py`, activado con
    `ENABLE_AUTO_DISCOVERY=true`) — para que un proyecto de investigación
    con acceso real a las APIs pueda hacer crecer el dataset solo, sin
    tener que disparar el alta a mano cada vez.
    """
    # Con otras métricas no se muestrea acá; abajo se muestrea solo para los
    # elegidos. Con `sort_by="normalized_er"`, orchestrator muestrea antes de
    # ordenar y truncar por categoría. Después `enrich_engagement` completa
    # solo los elegidos que sigan sin muestreo.
    existing_ids: set[tuple[str, str]] = set()
    if only_new:
        rows = await session.execute(select(TrackedChannel.platform, TrackedChannel.native_id))
        existing_ids = {(str(p), n) for p, n in rows.all()}
    by_platform = await discover_by_category_unified(
        # Con `only_new` se piden de más: los ya existentes se descartan después
        # y no deben comerse el cupo de cada categoría.
        platforms=[platform], limit_per_category=total_limit + len(existing_ids), sort_by=sort_by,
        with_engagement=False,
    )

    # Aplanamos a una lista de "carriles" (uno por categoría/tema de cada
    # plataforma) para repartir `total_limit` en ROUND-ROBIN -- un canal de
    # cada carril por vuelta, no categoría por categoría.
    lanes = [
        {"platform": p, "category": category_key, "label": category_label(p, category_key),
         "channels": channels, "next_index": 0, "tracked": 0}
        for p, by_category in by_platform.items()
        for category_key, channels in by_category.items()
    ]

    # Cachea el tipo de canal por (plataforma, categoría) para no repetir
    # la búsqueda/creación por cada canal de una misma categoría.
    channel_type_cache: dict[tuple[Platform, str], int] = {}
    errors: list[str] = []
    total_tracked = 0

    # 1) Elegir en ROUND-ROBIN qué canales se trackean (sin tocar la base).
    #    Un mismo canal puede aparecer en más de una categoría: cuenta una vez.
    selected: list[tuple[dict, UnifiedChannel]] = []
    seen_ids: set[str] = set()
    made_progress = True
    while len(selected) < total_limit and made_progress:
        made_progress = False
        for lane in lanes:
            if len(selected) >= total_limit:
                break
            if lane["next_index"] >= len(lane["channels"]):
                continue  # este carril ya se quedó sin canales, se saltea
            channel = lane["channels"][lane["next_index"]]
            lane["next_index"] += 1
            made_progress = True
            if channel.universal_id in seen_ids:
                continue
            seen_ids.add(channel.universal_id)
            platform_value = lane["platform"].value if hasattr(lane["platform"], "value") else str(lane["platform"])
            if (platform_value, channel.native_id) in existing_ids:
                continue
            selected.append((lane, channel))

    # 2) Muestrear el engagement (videos recientes) solo de los elegidos.
    enriched_by_id: dict[str, UnifiedChannel] = {}
    for p in by_platform:
        chosen = [c for lane, c in selected if lane["platform"] == p]
        for c in await enrich_engagement(p, chosen):
            enriched_by_id[c.universal_id] = c

    # 3) Guardar: alta (o reactivación) + primer snapshot de cada uno.
    for lane, picked in selected:
        channel = enriched_by_id.get(picked.universal_id, picked)
        try:
            cache_key = (lane["platform"], lane["category"])
            channel_type_id = channel_type_cache.get(cache_key)
            if channel_type_id is None:
                channel_type = await get_or_create_channel_type_by_name(session, lane["label"])
                channel_type_id = channel_type.id
                channel_type_cache[cache_key] = channel_type_id

            tracked = await create_tracked(
                session, platform=lane["platform"], native_id=channel.native_id, handle=channel.handle,
                label=None, name=channel.name, url=channel.url, channel_type_id=channel_type_id,
            )
            await upsert_snapshot_from_channel(session, tracked.id, channel)
            total_tracked += 1
            lane["tracked"] += 1
        except Exception as e:
            # Un canal individual que falla (p. ej. una violación de
            # constraint) puede dejar la sesión en estado "aborted" para
            # SQLAlchemy -- hay que hacer rollback antes de seguir con el
            # próximo canal, si no todos los que vengan después fallan en
            # cascada con el mismo error.
            await session.rollback()
            platform_value = lane["platform"].value if hasattr(lane["platform"], "value") else lane["platform"]
            errors.append(f"{platform_value}:{channel.native_id} — {e}")

    return DiscoverAndTrackResult(
        total_limit=total_limit,
        total_tracked=total_tracked,
        platforms=list(by_platform.keys()),
        by_category=[
            DiscoverAndTrackCategoryResult(
                platform=lane["platform"], category=lane["category"], label=lane["label"],
                channels_found=len(lane["channels"]), channels_tracked=lane["tracked"],
            )
            for lane in lanes
        ],
        errors=errors,
    )
