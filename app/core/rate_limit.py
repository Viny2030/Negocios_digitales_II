"""
Límite de intentos simple, en memoria, para /auth/login y /auth/register
(freno básico a fuerza bruta de contraseñas y a altas masivas de cuentas).

Ventana deslizante de 60 segundos, por IP de origen y, en el login, también por
cuenta. En memoria del proceso: alcanza con la única réplica que corre la app
(ver docs/deploy_railway.md).

La IP real llega por el proxy de Railway en `X-Real-IP`, y solo se le cree a ese
header dentro de Railway (`TRUST_X_REAL_IP`). `X-Forwarded-For` no se usa: lo
puede inventar cualquiera, y con eso saltearse el límite.
"""

import ipaddress
import time
from collections import defaultdict, deque

from fastapi import Request

from app.core.config import get_settings
from app.core.exceptions import TooManyRequestsError

settings = get_settings()

WINDOW_SECONDS = 60.0
_MAX_KEYS = 10_000
# Por cuenta se admiten más intentos que por IP: así otra persona no puede dejar afuera al dueño
# desde una sola IP, pero repartir los intentos entre muchas IP tampoco sirve.
_ACCOUNT_FACTOR = 3


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def hit(self, key: str, max_calls: int) -> bool:
        """Registra un intento; devuelve False si `key` superó `max_calls` en la ventana."""
        now = time.monotonic()
        if len(self._hits) >= _MAX_KEYS:  # no acumular claves viejas
            self._hits = defaultdict(
                deque, {k: h for k, h in self._hits.items() if h and now - h[-1] <= WINDOW_SECONDS},
            )
        hits = self._hits[key]
        while hits and now - hits[0] > WINDOW_SECONDS:
            hits.popleft()
        if len(hits) >= max_calls:
            return False
        hits.append(now)
        return True

    def reset(self) -> None:
        self._hits.clear()


auth_limiter = SlidingWindowLimiter()


def client_ip(request: Request) -> str:
    """IP de origen. Una IPv6 se reduce a su red /64, que es lo que recibe cada conexión."""
    direct = request.client.host if request.client else "desconocida"
    raw = request.headers.get("x-real-ip", "").strip() if settings.TRUST_X_REAL_IP else ""
    try:
        ip = ipaddress.ip_address(raw or direct)
    except ValueError:
        return direct
    if ip.version == 6 and ip.ipv4_mapped is None:
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return str(ip)


async def limit_auth_attempts(request: Request) -> None:
    """Dependencia de FastAPI para las rutas de /auth que reciben credenciales."""
    max_calls = settings.AUTH_RATE_LIMIT_PER_MINUTE
    if max_calls > 0 and not auth_limiter.hit(f"{request.url.path}:{client_ip(request)}", max_calls):
        raise TooManyRequestsError()


def limit_account_attempts(email: str) -> None:
    """Tope de intentos de login sobre una misma cuenta, vengan de la IP que vengan."""
    max_calls = settings.AUTH_RATE_LIMIT_PER_MINUTE * _ACCOUNT_FACTOR
    if max_calls > 0 and not auth_limiter.hit(f"cuenta:{email.strip().lower()}", max_calls):
        raise TooManyRequestsError()
