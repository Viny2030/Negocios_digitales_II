"""
Muestra cuántas semanas útiles hay para el análisis causal y qué se descartó. No calcula ningún efecto.

    python -m scripts.estado_panel_causal       # usa la base de DATABASE_URL; no la modifica
"""

import asyncio

import numpy as np

from app.db.session import get_session_ctx
from app.services.weekly_panel import WeeklyPanel, load_weekly_panel


def describe(panel: WeeklyPanel) -> str:
    lines = [f"Canales: {len(panel.channels)} · semanas cerradas: {len(panel.weeks)} · útiles: {panel.usable_weeks}"]
    counts = np.isfinite(panel.views).sum(axis=0)
    lines += [f"  semana del {week:%d/%m/%Y}: {n} canales con dato" for week, n in zip(panel.weeks, counts, strict=True)]
    if panel.stale_days:
        lines.append("Días en que YouTube no actualizó: " + ", ".join(f"{d:%d/%m/%Y}" for d in panel.stale_days))
    lines += [f"Descartadas, {reason}: {n}" for reason, n in panel.excluded.items()]
    ready = "Ya se puede estimar." if not panel.missing_weeks else f"Faltan {panel.missing_weeks} semanas para poder estimar."
    return "\n".join([*lines, ready])


async def main() -> None:
    async with get_session_ctx() as session:
        print(describe(await load_weekly_panel(session)))


if __name__ == "__main__":
    asyncio.run(main())
