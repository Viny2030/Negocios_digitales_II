"""
Muestra cuántas semanas útiles hay para el análisis causal y qué se descartó. No calcula ningún efecto.

    python -m scripts.estado_panel_causal       # usa la base de DATABASE_URL; no la modifica
"""

import asyncio

from app.db.session import get_session_ctx
from app.services.weekly_panel import WeeklyPanel, load_weekly_panel

REASONS = {
    "missing_photo": "sin foto en un extremo", "small_channel": "menos de 1.000 vistas",
    "fewer_videos": "bajó la cantidad de videos", "fewer_views": "bajaron las vistas",
}


def describe(panel: WeeklyPanel) -> str:
    lines = [f"Canales: {len(panel.channels)} · semanas cerradas: {len(panel.weeks)} · útiles: {panel.usable_weeks}"]
    lines += [f"  semana del {week:%d/%m/%Y}: {n} canales con dato" for week, n in zip(panel.weeks, panel.channels_by_week, strict=True)]
    if panel.stale_days:
        lines.append("Días que no se usan, porque repiten las vistas del anterior: " + ", ".join(f"{d:%d/%m/%Y}" for d in panel.stale_days))
    lines += [f"Descartadas, {REASONS[reason]}: {n}" for reason, n in panel.excluded.items()]
    ready = "Ya se puede estimar." if not panel.missing_weeks else f"Faltan {panel.missing_weeks} semanas para poder estimar."
    return "\n".join([*lines, ready])


async def main() -> None:
    async with get_session_ctx() as session:
        print(describe(await load_weekly_panel(session)))


if __name__ == "__main__":
    asyncio.run(main())
