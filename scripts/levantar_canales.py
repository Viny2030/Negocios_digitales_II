"""
Levantamiento diario de canales sin la API levantada: toma la foto del día de todos los canales
en seguimiento (el mismo `run_daily_snapshot` que usan el scheduler y POST /tracking/run-daily-job)
y termina. Lo corren los workflows `levantamiento-canales.yml` (principal) y
`levantamiento-canales-respaldo.yml` (respaldo, con `--solo-si-falta`).

    python -m scripts.levantar_canales [--solo-si-falta]

Se niega a correr si la foto saldría inventada o si la base no es la real:
  - sin `YOUTUBE_API_KEY`, o con el modo mock habilitado, sale con código 2 (los colectores
    devolverían datos simulados y se guardarían como si fueran reales);
  - si la base no tiene canales activos, sale con código 3 (lo más probable es que no se haya
    recuperado la base del día anterior; seguir subiría una base vacía como la "última").
Si ningún canal quedó con foto (cuota agotada, clave inválida) sale con código 1, así el
workflow no reemplaza la base anterior por una que no suma nada.

`--solo-si-falta`: si hoy ya tienen foto al menos el 98% de los canales activos, no consulta la
API (no gasta cuota) y lo informa. Es lo que hace el workflow de respaldo. Tampoco la consulta si
hoy no hay foto pero la última tiene menos de `MIN_HOURS_BETWEEN_PHOTOS`: pasa cuando GitHub demora
el respaldo hasta después de la medianoche UTC, y la foto nueva sería una copia de la anterior.

Revisa también los últimos `GAP_WINDOW_DAYS` días (sin contar hoy) y, si alguno quedó sin
ninguna foto, lo agrega al resumen y escribe `dias_sin_foto=AAAA-MM-DD,...` en `GITHUB_OUTPUT`
para que el mail lo avise en el asunto. Una foto perdida no se recupera (la API de YouTube no da
el histórico), pero así el hueco se ve el mismo día.

`--descubrir-hasta N`: en vez de la foto diaria, busca canales NUEVOS en las tendencias de
YouTube (todas las categorías × `DISCOVER_REGION_CODES`) y los suma al seguimiento hasta llegar
a N canales activos. Los que ya están en la base (activos o dados de baja) no cuentan ni se
reactivan. Si ya hay N o más, no busca canales. Después estima el país de los activos que no
lo declaran (`estimate_missing_countries`: el país de tendencias donde más aparecen sus videos;
no consulta la API si no hay ninguno sin país). Lo corre el workflow semanal
`descubrimiento-canales.yml`. Si hacía falta sumar canales y la búsqueda no sumó ninguno, sale
con código 1.

Deja el resumen en Markdown en `RESUMEN_PATH` (si está definido, lo usa el mail) y en
`GITHUB_STEP_SUMMARY`, y escribe en `GITHUB_OUTPUT` `resultado=tomada|ya_estaba|descubiertos|
completo` y `guardar=true` cuando la base cambió y hay que subirla.

Lee la base de `DATABASE_URL` como el resto de la app: el SQLite local por default, o el
Postgres de Railway cuando esa variable apunta ahí.
"""
import argparse
import asyncio
import os
import sys
from datetime import date, datetime, timedelta

from app.core.config import Settings, get_settings

EXIT_OK = 0
EXIT_NO_SNAPSHOTS = 1
EXIT_UNSAFE_CONFIG = 2
EXIT_EMPTY_DATABASE = 3

# Con `--solo-si-falta`, cobertura de hoy a partir de la cual no se vuelve a consultar la API.
# No se exige el 100%: un canal borrado de YouTube no vuelve nunca y haría correr el respaldo
# todos los días gastando cuota por nada. Una foto sin interacción medida cuenta como faltante;
# lo normal es que sean menos del 1% (canales sin videos públicos).
ALREADY_DONE_SHARE = 0.98

# Separa un respaldo demorado (la foto anterior es de esa misma tarde) de uno que hace falta: el
# primero del día es a las 17:47 UTC, casi 18 horas después de la foto más tardía del día anterior.
MIN_HOURS_BETWEEN_PHOTOS = 16

# Días hacia atrás (sin contar hoy) en los que se buscan fotos faltantes.
GAP_WINDOW_DAYS = 7


def config_problems(settings: Settings) -> list[str]:
    """Motivos por los que la foto no saldría de la API real de YouTube."""
    problems = []
    if not settings.YOUTUBE_API_KEY:
        problems.append("Falta YOUTUBE_API_KEY.")
    if settings.USE_MOCK_DATA_IF_NO_CREDENTIALS:
        problems.append("El modo mock está habilitado: definir USE_MOCK_DATA_IF_NO_CREDENTIALS=false.")
    return problems


def already_done(snapshots_today: int, active_channels: int) -> bool:
    return active_channels > 0 and snapshots_today >= active_channels * ALREADY_DONE_SHARE


def missing_days(dates_with_snapshots: set[date], first_snapshot: date | None, today: date) -> list[date]:
    """Días de la ventana (desde `first_snapshot`, nunca antes) sin ninguna foto, sin contar hoy."""
    if first_snapshot is None:
        return []
    start = max(first_snapshot, today - timedelta(days=GAP_WINDOW_DAYS))
    days = [start + timedelta(days=i) for i in range((today - start).days)]
    return [d for d in days if d not in dates_with_snapshots]


def missing_days_markdown(days: list[date]) -> str:
    if not days:
        return ""
    listed = ", ".join(f"{d:%d/%m/%Y}" for d in days)
    return (
        f"\n### Días sin foto (últimos {GAP_WINDOW_DAYS})\n\n"
        f"{listed}. Esas fotos no se pueden recuperar; revisar en Actions si el workflow no corrió "
        "o falló ese día.\n"
    )


def summary_markdown(result, active_channels: int) -> str:
    lines = [
        "## Levantamiento diario de canales",
        "",
        "| Canales activos | Fotos nuevas | Fotos actualizadas | Errores |",
        "| ---: | ---: | ---: | ---: |",
        f"| {active_channels} | {result.snapshots_created} | {result.snapshots_updated} | {len(result.errors)} |",
    ]
    if result.errors:
        lines += ["", "### Errores", ""] + [f"- {error}" for error in result.errors[:50]]
        if len(result.errors) > 50:
            lines.append(f"- … y {len(result.errors) - 50} más")
    return "\n".join(lines) + "\n"


def already_done_markdown(snapshots_today: int, active_channels: int, today: date) -> str:
    return (
        "## Levantamiento diario de canales\n\n"
        f"La foto del {today:%d/%m/%Y} ya estaba tomada: {snapshots_today} de {active_channels} canales activos. "
        "No se consultó la API.\n"
    )


def recent_photo_markdown(active_channels: int, today: date) -> str:
    return (
        "## Levantamiento diario de canales\n\n"
        f"El respaldo arrancó demorado, ya con fecha {today:%d/%m/%Y}, y la última foto de los {active_channels} "
        f"canales activos tiene menos de {MIN_HOURS_BETWEEN_PHOTOS} horas. No se consultó la API: la foto de hoy la "
        "toma la corrida principal.\n"
    )


def discovery_markdown(result, active_before: int, target: int) -> str:
    lines = [
        "## Búsqueda semanal de canales",
        "",
        "| Activos antes | Canales nuevos | Activos ahora | Objetivo | Errores |",
        "| ---: | ---: | ---: | ---: | ---: |",
        f"| {active_before} | {result.total_tracked} | {active_before + result.total_tracked} "
        f"| {target} | {len(result.errors)} |",
    ]
    by_category = [c for c in result.by_category if c.channels_tracked]
    if by_category:
        lines += ["", "| Categoría | Encontrados | Nuevos |", "| --- | ---: | ---: |"]
        lines += [f"| {c.label} | {c.channels_found} | {c.channels_tracked} |" for c in by_category]
    if result.errors:
        lines += ["", "### Errores", ""] + [f"- {error}" for error in result.errors[:50]]
        if len(result.errors) > 50:
            lines.append(f"- … y {len(result.errors) - 50} más")
    return "\n".join(lines) + "\n"


def discovery_complete_markdown(active_channels: int, target: int) -> str:
    return (
        "## Búsqueda semanal de canales\n\n"
        f"Ya hay {active_channels} canales activos (objetivo: {target}). No se buscaron canales nuevos.\n"
    )


def estimate_markdown(estimate) -> str:
    if estimate.candidates == 0:
        return "\n### País estimado\n\nTodos los canales activos tienen país declarado o estimado.\n"
    lines = [
        "",
        "### País estimado",
        "",
        f"De {estimate.candidates} canales activos sin país declarado ni estimado, se estimó el país "
        f"de {estimate.estimated} (por el país de tendencias donde más aparecen sus videos). "
        "Los demás no están hoy en tendencias o empatan entre países; se reintenta la semana que viene.",
    ]
    if estimate.by_country:
        lines += ["", "| País | Canales |", "| --- | ---: |"]
        lines += [f"| {country} | {count} |" for country, count in estimate.by_country.most_common()]
    return "\n".join(lines) + "\n"


SAVE_RESULTS = {"tomada", "descubiertos"}


def _write_outputs(
    summary: str, resultado: str | None, gaps: list[date] | None = None, guardar: bool = False,
) -> None:
    summary += missing_days_markdown(gaps or [])
    print(summary)
    for env_name in ("RESUMEN_PATH", "GITHUB_STEP_SUMMARY"):
        path = os.environ.get(env_name)
        if path:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(summary)
    output = os.environ.get("GITHUB_OUTPUT")
    if output and resultado:
        with open(output, "a", encoding="utf-8") as fh:
            fh.write(f"resultado={resultado}\n")
            if resultado in SAVE_RESULTS or guardar:
                fh.write("guardar=true\n")
    if output and gaps:
        with open(output, "a", encoding="utf-8") as fh:
            fh.write(f"dias_sin_foto={','.join(d.isoformat() for d in gaps)}\n")


async def run(only_if_missing: bool = False) -> int:
    settings = get_settings()
    problems = config_problems(settings)
    if problems:
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        return EXIT_UNSAFE_CONFIG

    # Imports diferidos: crean el engine de la base, que no hace falta si la configuración no sirve.
    from sqlalchemy import func, or_, select

    from app.db.models import ChannelMetricSnapshot, TrackedChannel
    from app.db.session import get_session_ctx, init_db
    from app.services.tracked_channels import list_tracked
    from app.services.worker import run_daily_snapshot

    await init_db()
    today = date.today()  # la misma fecha que pone el worker a las fotos
    async with get_session_ctx() as session:
        active_channels = len(await list_tracked(session, active_only=True))
        snapshots_today = (await session.execute(
            select(func.count())
            .select_from(ChannelMetricSnapshot)
            .join(TrackedChannel, ChannelMetricSnapshot.tracked_channel_id == TrackedChannel.id)
            .where(TrackedChannel.active.is_(True), ChannelMetricSnapshot.snapshot_date == today)
        )).scalar_one()
        # Fotos de YouTube sin interacción medida: si son muchas, el respaldo las completa.
        unmeasured_today = 0
        recent_photos = (await session.execute(
            select(func.count(ChannelMetricSnapshot.tracked_channel_id.distinct()))
            .join(TrackedChannel, ChannelMetricSnapshot.tracked_channel_id == TrackedChannel.id)
            .where(
                TrackedChannel.active.is_(True),
                ChannelMetricSnapshot.fetched_at > datetime.utcnow() - timedelta(hours=MIN_HOURS_BETWEEN_PHOTOS),
            )
        )).scalar_one()
        if settings.YOUTUBE_ENGAGEMENT_RECENT_VIDEOS > 0:
            measured = or_(
                func.coalesce(ChannelMetricSnapshot.engagement_videos_sampled, 0) > 0,  # NULL anularía el `~`
                ChannelMetricSnapshot.normalized_er > 0,
                ChannelMetricSnapshot.raw_interactions > 0,
            )
            unmeasured_today = (await session.execute(
                select(func.count())
                .select_from(ChannelMetricSnapshot)
                .join(TrackedChannel, ChannelMetricSnapshot.tracked_channel_id == TrackedChannel.id)
                .where(
                    TrackedChannel.active.is_(True), TrackedChannel.platform == "youtube",
                    ChannelMetricSnapshot.snapshot_date == today, ~measured,
                )
            )).scalar_one()
        first_snapshot = (await session.execute(select(func.min(ChannelMetricSnapshot.snapshot_date)))).scalar_one()
        recent_dates = set((await session.execute(
            select(ChannelMetricSnapshot.snapshot_date).distinct()
            .where(ChannelMetricSnapshot.snapshot_date >= today - timedelta(days=GAP_WINDOW_DAYS))
        )).scalars())
    gaps = missing_days(recent_dates, first_snapshot, today)
    if active_channels == 0:
        print("ERROR: la base no tiene canales activos; no se toma la foto.", file=sys.stderr)
        return EXIT_EMPTY_DATABASE

    if only_if_missing and already_done(snapshots_today - unmeasured_today, active_channels):
        _write_outputs(already_done_markdown(snapshots_today, active_channels, today), "ya_estaba", gaps)
        return EXIT_OK

    if only_if_missing and snapshots_today == 0 and already_done(recent_photos, active_channels):
        _write_outputs(recent_photo_markdown(active_channels, today), "ya_estaba", gaps)
        return EXIT_OK

    result = await run_daily_snapshot()
    if result.snapshots_created + result.snapshots_updated == 0:
        _write_outputs(summary_markdown(result, active_channels), None, gaps)
        print("ERROR: ningún canal quedó con foto (¿cuota agotada o clave inválida?).", file=sys.stderr)
        return EXIT_NO_SNAPSHOTS
    _write_outputs(summary_markdown(result, active_channels), "tomada", gaps)
    return EXIT_OK


async def run_discovery(target: int) -> int:
    settings = get_settings()
    problems = config_problems(settings)
    if problems:
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        return EXIT_UNSAFE_CONFIG

    from app.db.session import get_session_ctx, init_db
    from app.models.domain import Platform
    from app.services.tracked_channels import (
        discover_and_track_channels,
        estimate_missing_countries,
        list_tracked,
    )

    await init_db()
    async with get_session_ctx() as session:
        active_before = len(await list_tracked(session, active_only=True))
        if active_before == 0:
            print("ERROR: la base no tiene canales activos; no se busca sobre una base vacía.", file=sys.stderr)
            return EXIT_EMPTY_DATABASE
        missing = target - active_before
        result = None
        if missing > 0:
            result = await discover_and_track_channels(
                session, platform=Platform.YOUTUBE, total_limit=missing, only_new=True,
            )
        estimate = await estimate_missing_countries(session)

    country_md = estimate_markdown(estimate)
    countries_changed = estimate.estimated > 0
    if result is None:
        _write_outputs(discovery_complete_markdown(active_before, target) + country_md, "completo",
                       guardar=countries_changed)
        return EXIT_OK
    if result.total_tracked == 0:
        _write_outputs(discovery_markdown(result, active_before, target) + country_md, None,
                       guardar=countries_changed)
        print("ERROR: la búsqueda no sumó ningún canal (¿cuota agotada o sin canales nuevos en tendencias?).",
              file=sys.stderr)
        return EXIT_NO_SNAPSHOTS
    _write_outputs(discovery_markdown(result, active_before, target) + country_md, "descubiertos")
    return EXIT_OK


def main() -> None:
    parser = argparse.ArgumentParser(description="Foto diaria de los canales en seguimiento.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--solo-si-falta", action="store_true",
        help="No consultar la API si la foto de hoy ya está tomada (workflow de respaldo).",
    )
    group.add_argument(
        "--descubrir-hasta", type=int, metavar="N",
        help="Buscar canales nuevos en tendencias hasta tener N activos (workflow semanal).",
    )
    args = parser.parse_args()
    if args.descubrir_hasta is not None:
        if args.descubrir_hasta < 1:
            parser.error("--descubrir-hasta tiene que ser mayor que 0")
        sys.exit(asyncio.run(run_discovery(args.descubrir_hasta)))
    sys.exit(asyncio.run(run(only_if_missing=args.solo_si_falta)))


if __name__ == "__main__":
    main()
