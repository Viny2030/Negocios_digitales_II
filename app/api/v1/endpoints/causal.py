"""
Avance del análisis causal (pestaña "Causalidad"). Informa cuántas semanas útiles hay y qué se descartó; no
calcula ningún efecto (diseño: docs/diseno_inferencia_causal.md).
"""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_login
from app.db.session import get_session
from app.models.schemas import CausalExclusions, CausalStatusResponse, CausalWeek
from app.services.causal_panel import MIN_CHANNELS, MIN_WEEKS
from app.services.weekly_panel import load_weekly_panel

router = APIRouter(prefix="/causal", tags=["causal"])


@router.get(
    "/status", response_model=CausalStatusResponse, dependencies=[Depends(require_login)],
    summary="Semanas útiles para el análisis causal y datos descartados (sin efectos)",
)
async def get_causal_status(session: AsyncSession = Depends(get_session)) -> CausalStatusResponse:
    panel = await load_weekly_panel(session)
    return CausalStatusResponse(
        min_weeks=MIN_WEEKS,
        usable_weeks=panel.usable_weeks,
        missing_weeks=panel.missing_weeks,
        expected_date=panel.expected_date,
        channels=len(panel.channels),
        weeks=[
            CausalWeek(start=start, channels=n, usable=n >= MIN_CHANNELS)
            for start, n in zip(panel.weeks, panel.channels_by_week, strict=True)
        ],
        stale_days=panel.stale_days,
        excluded=CausalExclusions(**panel.excluded),
    )
