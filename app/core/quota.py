"""
Reserva de la cuota de YouTube: lo que consumen los usuarios no puede dejar sin cuota a la foto
diaria.

Cada llamada a la API pasa por `spend()`. Si la originó un pedido de usuario (`set_caller`, lo
llama `app.api.deps.require_full_access`), se cuenta y se corta al llegar al tope, por usuario o
del total. El worker, la búsqueda semanal y las rutas de administración no declaran usuario: no
se cuentan ni se cortan.

La foto diaria puede correr en otro proceso (GitHub Actions) que esta cuenta no ve. Por eso el tope
de los usuarios es fijo, la cuota menos `YOUTUBE_RESERVED_UNITS`, y no depende de lo ya gastado.

`search.list` tiene un cupo propio (100 llamadas por día) desde el 01/06/2026; las demás llamadas
que usa el proyecto cuestan 1 unidad cada una. Los dos se renuevan a medianoche de California.

La cuenta vive en memoria: alcanza con la única réplica de la app (igual que `rate_limit.py`) y
vuelve a cero si el proceso se reinicia.
"""
from collections import Counter
from contextvars import ContextVar
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.core.config import get_settings
from app.core.exceptions import QuotaReservedError

settings = get_settings()

_QUOTA_TIMEZONE = ZoneInfo("America/Los_Angeles")
# None = no es un pedido de usuario. ANONYMOUS = pedido sin sesión (solo en desarrollo).
ANONYMOUS = "anónimo"
_caller: ContextVar[str | None] = ContextVar("youtube_quota_caller", default=None)

_day: date | None = None
_spent: Counter[tuple[str, str]] = Counter()  # (cupo, usuario o "total") -> llamadas


def set_caller(user_id: int | None) -> None:
    _caller.set(ANONYMOUS if user_id is None else str(user_id))


def is_user_request() -> bool:
    return _caller.get() is not None


def reset() -> None:
    _spent.clear()


def spend(endpoint: str) -> None:
    """Cuenta una llamada a `endpoint`, o lanza `QuotaReservedError` si pasaría el tope."""
    global _day
    caller = _caller.get()
    if caller is None:
        return
    today = datetime.now(_QUOTA_TIMEZONE).date()
    if today != _day:
        _day = today
        _spent.clear()

    if endpoint == "search":
        bucket, total, per_user = "search", settings.YOUTUBE_DAILY_SEARCH_CALLS, settings.USER_DAILY_SEARCH_CALLS
    else:
        bucket = "units"
        total = max(settings.YOUTUBE_DAILY_QUOTA_UNITS - settings.YOUTUBE_RESERVED_UNITS, 0)
        per_user = settings.USER_DAILY_QUOTA_UNITS
    if _spent[bucket, "total"] >= total:
        raise QuotaReservedError("Se alcanzó el máximo de consultas a YouTube de hoy para todos los usuarios")
    if caller != ANONYMOUS and _spent[bucket, caller] >= per_user:
        raise QuotaReservedError("Alcanzaste tu máximo de consultas a YouTube de hoy")
    _spent[bucket, "total"] += 1
    _spent[bucket, caller] += 1
