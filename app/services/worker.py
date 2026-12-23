"""
Worker diario — Pilar 2 del diseño original ("Persistencia y Worker Diario").

Recorre los canales trackeados activos, agrupados por plataforma, pide su
estado actual a los collectors (en lote cuando la plataforma lo soporta —
ver `get_channels_batch` en cada colector) y guarda un snapshot por canal
para el día de hoy. Pensado para dispararse:

  - Automáticamente, una vez por día, vía el scheduler de `core/scheduler.py`.
  - A mano, para probar sin esperar 24hs, vía POST /api/v1/tracking/run-daily-job.

Es tolerante a fallos por canal individual: si uno falla (borrado, rate
limit puntual, no encontrado) el resto del lote sigue procesándose y el
error queda reportado en `DailyJobResult.errors` en vez de tirar abajo
todo el job.
"""
import logging
from dataclasses import dataclass, field

from app.core.config import get_settings
from app.db.models import TrackedChannel
from app.db.session import get_session_ctx
from app.models.domain import Platform
from app.models.schemas import UnifiedChannel
from app.services.analytics.normalizer import normalize_channels
from app.services.collectors.tiktok import TikTokCollector
from app.services.collectors.youtube import YouTubeCollector
from app.services.tracked_channels import delete_snapshots_older_than, list_tracked, save_snapshots

logger = logging.getLogger("channel_analytics.worker")

_COLLECTORS = {Platform.YOUTUBE: YouTubeCollector, Platform.TIKTOK: TikTokCollector}


@dataclass
class DailyJobResult:
    channels_evaluated: int = 0
    snapshots_created: int = 0
    snapshots_updated: int = 0
    snapshots_deleted: int = 0  # por SNAPSHOT_RETENTION_DAYS
    errors: list[str] = field(default_factory=list)


def _index_tracked(tracked_list: list[TrackedChannel]) -> dict[str, TrackedChannel]:
    """
    Índice para emparejar lo que devuelve la API con el canal que lo originó.
    No se puede asumir que el orden de la respuesta en lote coincide con el
    pedido, así que se busca por ID nativo y, de respaldo, por handle (p. ej.
    si trackeaste un canal de YouTube por @handle, la API devuelve su UC-id
    real y hay que reconciliarlo igual).
    """
    index: dict[str, TrackedChannel] = {}
    for tc in tracked_list:
        for handle in (tc.handle, tc.native_id):
            if handle:
                index.setdefault("@" + handle.lstrip("@").lower(), tc)
    # Después de los handles: el ID nativo tiene prioridad.
    index.update({tc.native_id: tc for tc in tracked_list})
    return index


async def run_daily_snapshot() -> DailyJobResult:
    settings = get_settings()
    result = DailyJobResult()

    async with get_session_ctx() as session:
        tracked = await list_tracked(session, active_only=True)
        # Sueltos de la sesión: un rollback al guardar vencería estos objetos.
        session.expunge_all()
        result.channels_evaluated = len(tracked)
        if not tracked:
            return result

        by_platform: dict[Platform, list[TrackedChannel]] = {}
        for tc in tracked:
            platform = Platform(tc.platform)
            by_platform.setdefault(platform, []).append(tc)

        for platform, group in by_platform.items():
            collector_cls = _COLLECTORS.get(platform)
            if collector_cls is None:
                result.errors.append(f"Plataforma sin colector: {platform}")
                continue
            collector = collector_cls()
            identifiers = [tc.native_id for tc in group]

            try:
                raw_results = await collector.get_channels_batch(identifiers)
            except Exception as exc:  # noqa: BLE001 - reportar y seguir con otras plataformas
                result.errors.append(f"{platform.value}: fallo al consultar canales en lote: {exc}")
                continue

            try:
                unified = normalize_channels(raw_results, platform)
            except Exception as exc:  # noqa: BLE001
                result.errors.append(f"{platform.value}: fallo al normalizar resultados: {exc}")
                continue

            index = _index_tracked(group)
            to_save: dict[int, UnifiedChannel] = {}
            for channel in unified:
                handle = (channel.handle or "").lstrip("@").lower()
                tracked_channel = index.get(channel.native_id) or (index.get("@" + handle) if handle else None)
                if tracked_channel is None:
                    result.errors.append(
                        f"{platform.value}: no se pudo emparejar '{channel.native_id}' con un canal trackeado"
                    )
                    continue
                to_save[tracked_channel.id] = channel

            saved = await save_snapshots(session, list(to_save.items()))
            result.snapshots_created += saved.created
            result.snapshots_updated += saved.updated
            native_ids = {tc.id: tc.native_id for tc in group}
            for tracked_id, detail in saved.errors:
                result.errors.append(f"{platform.value}:{native_ids[tracked_id]}: error guardando snapshot: {detail}")

            # Lo que falló al consultar va en una sola línea: puede ser un lote entero de 50.
            failed = collector.failed_identifiers
            if failed:
                reasons = ", ".join(sorted({str(exc) for exc in collector.failures}))
                result.errors.append(f"{platform.value}: {len(failed)} canales sin foto porque falló la consulta: {reasons}")
            if collector.engagement_failures:
                result.errors.append(
                    f"{platform.value}: {collector.engagement_failures} canales con foto pero sin dato de interacción "
                    "(falló la consulta de sus videos recientes)"
                )
            for tc in group:
                if tc.id not in to_save and tc.native_id not in failed:
                    result.errors.append(f"{platform.value}:{tc.native_id}: no devuelto por la API (¿borrado o renombrado?)")

        if settings.SNAPSHOT_RETENTION_DAYS is not None:
            result.snapshots_deleted = await delete_snapshots_older_than(session, settings.SNAPSHOT_RETENTION_DAYS)
            logger.info("Retención de %s días: %s fotos borradas",
                        settings.SNAPSHOT_RETENTION_DAYS, result.snapshots_deleted)

    return result
