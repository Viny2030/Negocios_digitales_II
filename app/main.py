"""
Punto de entrada de la aplicación FastAPI.

Ejecutar en desarrollo:
    uvicorn app.main:app --reload

Documentación interactiva autogenerada:
    /docs        (Swagger UI)
    /redoc       (ReDoc)

Dashboard visual (canales, temáticas, seguimiento diario y métricas del medio):
    /dashboard
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api.deps import consume_report_credit_on_success
from app.api.v1.router import api_router
from app.core.config import get_settings, production_safety_warnings
from app.core.exceptions import register_exception_handlers
from app.core.scheduler import shutdown_scheduler, start_scheduler
from app.db.session import get_session_ctx, init_db

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("channel_analytics.startup")
# httpx registra cada URL completa en INFO, y YouTube Data API lleva la clave en el query
# string (?key=...): sin esto, YOUTUBE_API_KEY queda escrita en los logs locales y de Railway.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

settings = get_settings()

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DOCS_DIR = BASE_DIR.parent / "docs"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: crea las tablas (dim_channels / fact_channel_metrics_daily)
    # si todavía no existen, y arranca el scheduler del worker diario.
    # Chequeo de seguridad ANTES de tocar la base o arrancar el scheduler:
    #   - en producción (APP_ENV=production, automático dentro de Railway) la
    #     app NO arranca con un default inseguro -- un deploy público con
    #     ADMIN_TOKEN vacío deja que cualquiera se asigne el plan premium, y
    #     con el JWT_SECRET_KEY del repo cualquiera forja sesiones;
    #   - en desarrollo solo avisa en el log (no rompe el uso local sin .env).
    problems = production_safety_warnings(settings)
    if problems and settings.is_production:
        raise RuntimeError(
            "Configuración insegura para producción (APP_ENV=production), la app no arranca: "
            + " | ".join(problems)
        )
    for warning in problems:
        logger.warning("CONFIG INSEGURA PARA UN DEPLOY PÚBLICO: %s", warning)
    logger.info(
        "Entorno: %s · modo mock %s", settings.APP_ENV,
        "habilitado" if settings.USE_MOCK_DATA_IF_NO_CREDENTIALS else "deshabilitado",
    )

    await init_db()
    if settings.is_production and settings.ENABLE_SCHEDULER:
        logger.warning(
            "ENABLE_SCHEDULER=true: si GitHub Actions también toma la foto diaria, se gasta el doble de cuota"
        )
    start_scheduler()
    yield
    # Shutdown: apaga el scheduler prolijamente.
    shutdown_scheduler()


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description=(
        "Sistema unificado de analítica de canales de contenido. "
        "Fase actual: YouTube + TikTok."
    ),
    lifespan=lifespan,
)

# `allow_credentials=True` combinado con un origen comodín ("*") es una
# combinación que el spec de CORS no permite (los navegadores descartan la
# respuesta) — Starlette la aceptaba sin quejarse y terminaba mandando las
# dos cabeceras a la vez, lo que en la práctica es un CORS abierto a
# cualquier origen disfrazado de "credenciales exigidas". Con la lista de
# orígenes default (`["*"]`) se desactiva `allow_credentials`; al definir
# `CORS_ALLOWED_ORIGINS` con dominios concretos en `.env`, se habilita solo
# para esos.
_cors_allow_all_origins = "*" in settings.CORS_ALLOWED_ORIGINS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ALLOWED_ORIGINS,
    allow_credentials=not _cors_allow_all_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_exception_handlers(app)
# Descuenta el crédito del plan 'unica' solo cuando la respuesta sale bien
# (ver `app/api/deps.py::require_full_access`).
app.middleware("http")(consume_report_credit_on_success)
app.include_router(api_router, prefix=settings.API_V1_PREFIX)

# El dashboard es un único HTML+JS+CSS estático que consume la propia API
# (mismo origen, sin problemas de CORS) — ver app/static/dashboard.html.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/dashboard", tags=["dashboard"], summary="Dashboard visual: canales, temáticas, seguimiento diario y métricas del medio", include_in_schema=False)
async def dashboard() -> FileResponse:
    return FileResponse(STATIC_DIR / "dashboard.html")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> FileResponse:
    return FileResponse(STATIC_DIR / "favicon.ico")


@app.get(
    "/manual/es", tags=["docs"], summary="Manual de métricas explicadas (Español)", include_in_schema=False,
)
async def manual_es() -> FileResponse:
    """
    Sirve `docs/manual_metricas_es.md` — el manual, en texto plano
    Markdown, no vive dentro del dashboard (que es solo HTML/JS/CSS
    contra la API): esta ruta es un atajo para abrirlo con un clic desde
    ahí en vez de tener que ir a buscarlo en el explorador de archivos.
    """
    return FileResponse(DOCS_DIR / "manual_metricas_es.md", media_type="text/markdown; charset=utf-8")


@app.get(
    "/manual/en", tags=["docs"], summary="Metrics manual (English)", include_in_schema=False,
)
async def manual_en() -> FileResponse:
    """Sirve `docs/manual_metricas_en.md` — ver `manual_es()` arriba."""
    return FileResponse(DOCS_DIR / "manual_metricas_en.md", media_type="text/markdown; charset=utf-8")


@app.get("/guia", tags=["docs"], summary="Guía de uso con grafos (Español)", include_in_schema=False)
async def guia_es() -> FileResponse:
    return FileResponse(STATIC_DIR / "guia.html", media_type="text/html")


@app.get("/guia/en", tags=["docs"], summary="User guide with graphs (English)", include_in_schema=False)
async def guia_en() -> FileResponse:
    return FileResponse(STATIC_DIR / "guia_en.html", media_type="text/html")


@app.get("/guia/diagramas", tags=["docs"], summary="Grafos técnicos del sistema (Español)", include_in_schema=False)
async def guia_diagramas_es() -> FileResponse:
    return FileResponse(STATIC_DIR / "diagramas.html", media_type="text/html")


@app.get("/guia/en/diagramas", tags=["docs"], summary="System technical graphs (English)", include_in_schema=False)
async def guia_diagramas_en() -> FileResponse:
    return FileResponse(STATIC_DIR / "diagramas_en.html", media_type="text/html")


@app.get("/guia/antifraude", tags=["docs"], summary="Antifraude y métricas nuevas (Español)", include_in_schema=False)
async def guia_antifraude_es() -> FileResponse:
    return FileResponse(STATIC_DIR / "antifraude.html", media_type="text/html")


@app.get("/guia/en/antifraude", tags=["docs"], summary="Anti-fraud and new metrics (English)", include_in_schema=False)
async def guia_antifraude_en() -> FileResponse:
    return FileResponse(STATIC_DIR / "antifraude_en.html", media_type="text/html")


@app.get("/guia/causal", tags=["docs"], summary="Inferencia causal: grafo y supuestos (Español)", include_in_schema=False)
async def guia_causal_es() -> FileResponse:
    return FileResponse(STATIC_DIR / "causal.html", media_type="text/html")


@app.get("/guia/en/causal", tags=["docs"], summary="Causal inference: graph and assumptions (English)", include_in_schema=False)
async def guia_causal_en() -> FileResponse:
    return FileResponse(STATIC_DIR / "causal_en.html", media_type="text/html")


@app.get("/health", tags=["health"], summary="Control de salud: la app responde y llega a la base")
async def health() -> JSONResponse:
    """200 si la base responde en menos de 5 segundos; si no, 503. Es el healthcheck de Railway."""
    try:
        async with asyncio.timeout(5):
            async with get_session_ctx() as session:
                await session.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001 - cualquier falla de la base es "no saludable"
        logger.exception("Control de salud: la base no responde")
        return JSONResponse({"status": "error", "database": "no responde"}, status_code=503)
    return JSONResponse({"status": "ok", "database": "ok"})


@app.get("/", tags=["health"], summary="Datos de la app (no revisa la base: ver /health)")
async def health_check() -> dict:
    return {
        "status": "ok",
        "app": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "platforms_supported": ["youtube", "tiktok"],
        "environment": settings.APP_ENV,
        "mock_mode_available": settings.USE_MOCK_DATA_IF_NO_CREDENTIALS,
        "daily_scheduler_enabled": settings.ENABLE_SCHEDULER,
        "dashboard": "/dashboard",
    }
