"""
Configuración central de la aplicación.

Usa Pydantic v2 Settings para cargar variables de entorno (.env) con
validación de tipos. Solo se incluyen las credenciales necesarias para
las plataformas activas en esta fase: YouTube y TikTok.
"""
import os
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_discover_regions() -> list[str]:
    return ["AR", "MX", "ES", "US", "CO", "CL", "PE", "UY"]


# Default de desarrollo de JWT_SECRET_KEY — separado en una constante (en vez
# de repetir el literal) para poder detectarlo en `production_safety_warnings`
# sin que un futuro cambio del valor default rompa esa detección.
_DEV_JWT_SECRET_KEY = "dev-only-secret-cambiar-en-produccion-negocios-digitales-ii"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # --- Entorno ---
    # "development" (local) o "production" (deploy público). Si no se define,
    # se detecta solo: dentro de Railway (variable RAILWAY_ENVIRONMENT_NAME,
    # que Railway inyecta siempre) es "production"; en cualquier otro lado,
    # "development". En producción:
    #   - el modo mock queda APAGADO (salvo que se fuerce
    #     USE_MOCK_DATA_IF_NO_CREDENTIALS=true a propósito): una plataforma sin
    #     credenciales se omite en vez de devolver datos inventados;
    #   - la app NO arranca si falta ADMIN_TOKEN o si JWT_SECRET_KEY sigue en
    #     el default de desarrollo (ver `production_safety_warnings`).
    APP_ENV: Literal["development", "production"] | None = None

    # --- Metadatos de la app ---
    APP_NAME: str = "Channel Analytics Core"
    APP_VERSION: str = "0.1.0"
    API_V1_PREFIX: str = "/api/v1"
    DEBUG: bool = False

    # --- CORS ---
    # Default `["*"]` (cualquier origen) para que el dashboard y Swagger UI
    # funcionen de una sin configurar nada en local. IMPORTANTE: con "*" en
    # la lista, `app/main.py` desactiva `allow_credentials` automáticamente
    # — el spec de CORS prohíbe combinar origen comodín con credenciales
    # (los navegadores ignoran la respuesta), así que dejar ambos a la vez
    # no protege nada, solo esconde que en la práctica el CORS queda
    # abierto. Antes de un deploy público, poner acá los dominios reales
    # (separados por coma): `CORS_ALLOWED_ORIGINS=https://tu-dashboard.com`.
    # El `| str` hace falta: con `list[str]` solo, pydantic-settings intenta leer la variable de
    # entorno como JSON y la app no arranca con el formato separado por comas.
    CORS_ALLOWED_ORIGINS: list[str] | str = Field(default_factory=lambda: ["*"])

    @field_validator("CORS_ALLOWED_ORIGINS", "DISCOVER_REGION_CODES", mode="before")
    @classmethod
    def _split_comma_separated(cls, value):
        """Acepta tanto una lista JSON como una cadena separada por comas en `.env`."""
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    # --- YouTube Data API v3 ---
    YOUTUBE_API_KEY: str | None = None
    YOUTUBE_API_BASE_URL: str = "https://www.googleapis.com/youtube/v3"
    # Cuota diaria estándar del proyecto (10.000 unidades/día)
    YOUTUBE_DAILY_QUOTA_UNITS: int = 10_000
    # `search.list` tiene un cupo aparte desde el 01/06/2026: 100 llamadas por día.
    YOUTUBE_DAILY_SEARCH_CALLS: int = Field(default=100, ge=0)
    # Unidades que los pedidos de usuarios no pueden tocar. La foto de 2.000 canales usa unas 2.440
    # y la búsqueda semanal, hasta unas 1.000 más (ver `app/core/quota.py`).
    YOUTUBE_RESERVED_UNITS: int = Field(default=4_000, ge=0)
    # Tope por usuario y por día.
    USER_DAILY_QUOTA_UNITS: int = Field(default=1_500, ge=0)
    USER_DAILY_SEARCH_CALLS: int = Field(default=20, ge=0)
    # Engagement de YouTube: la API ya NO devuelve `commentCount` a nivel canal
    # (ni likes agregados), así que el NER se calcula sobre los últimos N videos
    # subidos de cada canal: (likes + comentarios) / vistas de esos videos.
    # Costo de cuota: 1 unidad por canal (playlistItems) + 1 unidad cada 50
    # videos (videos.list en lote) -- con N=10, unas 1,2 unidades por canal.
    # 0 = desactivado (el NER de YouTube queda como "no disponible").
    YOUTUBE_ENGAGEMENT_RECENT_VIDEOS: int = Field(default=10, ge=0, le=50)

    # --- TikTok (Research/Display API oficial) ---
    TIKTOK_CLIENT_KEY: str | None = None
    TIKTOK_CLIENT_SECRET: str | None = None
    TIKTOK_API_BASE_URL: str = "https://open.tiktokapis.com/v2"

    # Si no hay credenciales configuradas, los colectores devuelven datos
    # simulados (modo mock) en lugar de fallar, para poder desarrollar y
    # probar el pipeline end-to-end sin depender de aprobaciones externas.
    USE_MOCK_DATA_IF_NO_CREDENTIALS: bool = True

    # --- HTTP client ---
    HTTP_TIMEOUT_SECONDS: float = 15.0
    HTTP_MAX_CONCURRENT_REQUESTS: int = 10
    # Intentos por llamada a YouTube ante fallas pasajeras (red, 5xx, límite por minuto). La espera
    # se duplica en cada intento.
    HTTP_MAX_ATTEMPTS: int = Field(default=4, ge=1, le=8)
    HTTP_RETRY_BASE_SECONDS: float = Field(default=1.0, ge=0)

    # --- Límites de negocio (ver matriz de límites) ---
    DEFAULT_SEARCH_LIMIT: int = 25
    MAX_SEARCH_LIMIT: int = 2000

    # --- Persistencia (seguimiento diario de canales) ---
    # SQLite por defecto: cero configuración, un archivo en el propio proyecto.
    # Cambiar a postgresql+asyncpg://... para usar el servicio de docker-compose.
    DATABASE_URL: str = "sqlite+aiosqlite:///./channel_analytics.db"

    @field_validator("DATABASE_URL")
    @classmethod
    def _normalize_database_url(cls, value: str) -> str:
        """
        Railway (y la mayoría de los proveedores de Postgres gestionado)
        inyectan `DATABASE_URL` con el esquema clásico `postgres://` o
        `postgresql://` (que SQLAlchemy resuelve al driver síncrono
        psycopg2 por default). El engine de este proyecto es async, así
        que necesita explícitamente el dialecto `+asyncpg` — se reescribe
        acá para no depender de editar a mano la variable en el dashboard
        de Railway cada vez que se reprovisiona la base.
        """
        if value.startswith("postgres://"):
            return "postgresql+asyncpg://" + value[len("postgres://"):]
        if value.startswith("postgresql://"):
            return "postgresql+asyncpg://" + value[len("postgresql://"):]
        return value

    # Días que se conservan las fotos. None = todas. Con un valor, cada foto diaria BORRA las más
    # viejas y no se pueden recuperar. Ver docs/politicas_youtube.md: sin autorización de Google,
    # YouTube permite guardar estadísticas públicas hasta 30 días; con autorización, 36 meses.
    SNAPSHOT_RETENTION_DAYS: int | None = Field(default=None, ge=1)

    # --- Worker de seguimiento (dim_channels / fact_channel_metrics_daily) ---
    # Apagado: la foto diaria la toma GitHub Actions, también después de desplegar en Railway
    # (escribe en el mismo Postgres con el secret DATABASE_URL). Con los dos prendidos se toman dos
    # fotos por día y se gasta el doble de cuota. Poner true solo si no se usa Actions.
    ENABLE_SCHEDULER: bool = False
    # Corre todos los días por default ("*") — para un proyecto de
    # investigación con acceso real a las APIs conviene un snapshot diario
    # en vez de semanal. `DAILY_JOB_DAY_OF_WEEK` acepta la sintaxis de
    # APScheduler CronTrigger ("mon".."sun", "mon-fri", etc.) si se prefiere
    # volver a una cadencia semanal.
    DAILY_JOB_DAY_OF_WEEK: str = "*"
    DAILY_JOB_HOUR_UTC: int = 9
    DAILY_JOB_MINUTE_UTC: int = 0
    # Si se define, los endpoints /api/v1/tracking/* exigen este valor en el
    # header 'X-Admin-Token'. Vacío/None = sin protección (uso local).
    ADMIN_TOKEN: str | None = None

    # --- Alta automática de canales nuevos (investigación) ---
    # Job periódico independiente del snapshot diario: descubre canales
    # reales de todos los temas/categorías (mismo camino que
    # POST /tracking/discover-and-track) y los agrega al seguimiento solo,
    # para que el dataset crezca sin disparar el alta a mano. Pensado para
    # un proyecto de investigación con acceso real a las APIs — en `false`
    # por default para no gastar cuota de golpe en un clon nuevo del repo.
    ENABLE_AUTO_DISCOVERY: bool = False
    AUTO_DISCOVERY_PLATFORM: str = "all"  # "youtube" | "tiktok" | "all"
    AUTO_DISCOVERY_TOTAL_LIMIT: int = 200
    AUTO_DISCOVERY_SORT_BY: str = "followers"  # followers | total_views | total_posts | normalized_er
    # Corre 1 vez por semana por default (domingo, antes del primer
    # snapshot diario de la semana) — sintaxis CronTrigger, igual que
    # DAILY_JOB_DAY_OF_WEEK.
    AUTO_DISCOVERY_DAY_OF_WEEK: str = "sun"
    AUTO_DISCOVERY_HOUR_UTC: int = 8
    AUTO_DISCOVERY_MINUTE_UTC: int = 0

    # --- Descubrimiento multi-tema (GET /channels/discover, /discover/by-category) ---
    # Región usada como default cuando se pide una sola (p. ej. vía query
    # param `region_code`). Para la pasada "todos los temas" se combinan
    # varias regiones a la vez — ver DISCOVER_REGION_CODES.
    DISCOVER_REGION_CODE: str = "AR"
    # Regiones combinadas por default al descubrir (más regiones = más
    # variedad de canales, ver README). Cada región agrega, como mucho,
    # `len(DISCOVER_CATEGORY_IDS) * DISCOVER_PAGES_PER_REGION_CATEGORY`
    # llamadas a `videos.list` (1 unidad de cuota c/u) — barato incluso con
    # varias regiones.
    DISCOVER_REGION_CODES: list[str] | str = Field(default_factory=_default_discover_regions)
    # Páginas de `videos.list chart=mostPopular` a recorrer por combinación
    # región+categoría (maxResults=50/página, tope real de YouTube ronda los
    # ~200 videos por trending). Subir esto junta más canales por corrida a
    # costa de más llamadas (todas de 1 unidad) y más tiempo de respuesta.
    DISCOVER_PAGES_PER_REGION_CATEGORY: int = 2
    # Tope "práctico" de `limit`/`limit_per_category` en /channels/discover*:
    # no hay un límite duro de la API (channels.list no tiene tope de lote,
    # solo pagina de a 50), esto es solo una salvaguarda para no pedir un
    # número absurdo por accidente.
    DISCOVER_MAX_LIMIT: int = 2000
    DISCOVER_DEFAULT_LIMIT_PER_CATEGORY: int = 30

    # --- Autenticación y suscripciones (planes: free/unica/mensual/premium) ---
    # Firma los JWT de sesión emitidos por /api/v1/auth/{register,login}.
    # IMPORTANTE: este default es solo para desarrollo/proyecto universitario
    # — en un despliegue real hay que sobreescribirlo en `.env` con un valor
    # secreto propio (nunca commitear ese valor real).
    JWT_SECRET_KEY: str = _DEV_JWT_SECRET_KEY
    JWT_ALGORITHM: str = "HS256"
    # Duración del token de sesión: 7 días por default.
    JWT_EXPIRE_MINUTES: int = 60 * 24 * 7
    # Días de vigencia por defecto al simular una alta de 'mensual'/'premium'
    # vía POST /auth/admin/set-plan cuando no se especifica `active_days`.
    DEFAULT_PLAN_ACTIVE_DAYS: int = 30
    # Interruptor general del gating por plan: en `False` (default), toda la
    # arquitectura de cuentas/planes/premium queda armada y funcionando
    # (podés registrarte, loguearte, simular planes, usar /premium/*), pero
    # `/analyze`, `/channels/*` y `/analytics/*` (excepto benchmarks) NO
    # exigen sesión ni plan activo — se comportan como antes de agregar
    # suscripciones. Poner en `True` (en `.env`) para exigir de verdad un
    # plan activo en esos endpoints (p. ej. para una demo/entrega formal).
    REQUIRE_SUBSCRIPTION: bool = False
    # Exige sesión iniciada (con cualquier plan) en esos mismos endpoints aunque
    # REQUIRE_SUBSCRIPTION sea false. Sin definir: true en producción, false en desarrollo.
    REQUIRE_LOGIN: bool | None = None
    # Si cualquiera puede crearse una cuenta. En false, `POST /auth/register` pide `X-Admin-Token`.
    # Sin definir: false en producción, true en desarrollo. El programa de investigadores de YouTube
    # no permite mostrar los datos de los canales a terceros (ver docs/politicas_youtube.md).
    OPEN_REGISTRATION: bool | None = None
    # Plan 'unica': cada crédito abre una "ventana de reporte" de estas horas
    # durante la cual todas las consultas de estadística son libres (un
    # reporte = una sesión de análisis, no una sola llamada a la API). El
    # crédito se descuenta solo cuando la primera consulta de la ventana
    # termina bien -- una request que falla (400/422/502...) no lo gasta.
    UNICA_REPORT_WINDOW_HOURS: int = Field(default=24, ge=1)

    # Límite de intentos para /auth/login y /auth/register, por IP y por
    # minuto (freno básico a fuerza bruta y altas masivas). 0 = sin límite.
    AUTH_RATE_LIMIT_PER_MINUTE: int = Field(default=10, ge=0)
    # Tomar la IP del cliente de `X-Real-IP`. Solo es seguro detrás de un proxy que siempre escriba
    # ese header. Sin definir: true dentro de Railway, false en cualquier otro lado.
    TRUST_X_REAL_IP: bool | None = None

    @model_validator(mode="after")
    def _resolve_environment(self):
        if self.APP_ENV is None:
            on_railway = bool(os.environ.get("RAILWAY_ENVIRONMENT_NAME") or os.environ.get("RAILWAY_ENVIRONMENT"))
            self.APP_ENV = "production" if on_railway else "development"
        if self.APP_ENV == "production" and "USE_MOCK_DATA_IF_NO_CREDENTIALS" not in self.model_fields_set:
            self.USE_MOCK_DATA_IF_NO_CREDENTIALS = False
        if self.TRUST_X_REAL_IP is None:
            self.TRUST_X_REAL_IP = bool(os.environ.get("RAILWAY_ENVIRONMENT_NAME"))
        if self.REQUIRE_LOGIN is None:
            self.REQUIRE_LOGIN = self.APP_ENV == "production"
        if self.OPEN_REGISTRATION is None:
            self.OPEN_REGISTRATION = self.APP_ENV != "production"
        return self

    @property
    def is_production(self) -> bool:
        return self.APP_ENV == "production"


@lru_cache
def get_settings() -> Settings:
    """Devuelve una instancia cacheada de Settings (singleton)."""
    return Settings()


def production_safety_warnings(settings: Settings) -> list[str]:
    """
    Chequeo "amistoso" (no bloquea el arranque) de configuración insegura
    para un deploy público — se loguea como WARNING en el startup de
    FastAPI (ver `app/main.py::lifespan`). Cubre justo los dos defaults de
    desarrollo que el README pide sobreescribir antes de deployar a
    Railway (sección "Deploy en Railway"), para que quede visible en los
    logs y no dependa de que alguien se acuerde de leer el README:

      - `JWT_SECRET_KEY` sigue siendo el default hardcodeado en el código
        público del repo -> cualquiera puede forjar un JWT de sesión válido
        para cualquier usuario.
      - `ADMIN_TOKEN` vacío -> las rutas de escritura de `/tracking/*`,
        `/catalog/*` y, la más sensible, `POST /auth/admin/set-plan` (única
        forma de "cobrar" un plan hoy) quedan abiertas sin autenticación.

    Ambos son perfectamente normales en desarrollo local (por eso esto solo
    avisa, no rechaza arrancar) — el objetivo es que sea imposible pasarlos
    por alto una vez que la app queda expuesta públicamente.
    """
    warnings: list[str] = []
    if settings.JWT_SECRET_KEY == _DEV_JWT_SECRET_KEY:
        warnings.append(
            "JWT_SECRET_KEY sigue siendo el valor default de desarrollo (hardcodeado en el código "
            "público del repo) — cualquiera puede forjar tokens de sesión válidos. Sobreescribilo en "
            "las variables de entorno del deploy antes de exponer la API públicamente."
        )
    if not settings.ADMIN_TOKEN:
        warnings.append(
            "ADMIN_TOKEN no está configurado — las rutas de escritura de /tracking/*, /catalog/* y "
            "POST /auth/admin/set-plan (alta/cambio de plan) quedan abiertas sin protección. Configurá "
            "ADMIN_TOKEN en las variables de entorno del deploy antes de exponer la API públicamente."
        )
    return warnings
