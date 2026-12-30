"""
Schemas Pydantic v2: contratos de request/response de la API pública
y la entidad universal `UnifiedChannel` que normaliza YouTube y TikTok
bajo un mismo esquema.
"""
from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.core.config import get_settings
from app.models.domain import ContentFormat, ContentTier, Plan, Platform

_settings = get_settings()

# Los id son INTEGER: uno más grande hacía fallar la consulta a la base.
MAX_DB_ID = 2**31 - 1

# ─────────────────────────────────────────────────────────────────────────
# Entidad Universal Canal
# ─────────────────────────────────────────────────────────────────────────

class UnifiedChannel(BaseModel):
    """Representación normalizada de un canal, sin importar su plataforma origen."""

    model_config = ConfigDict(use_enum_values=True)

    universal_id: str = Field(..., description="ID único global: '<platform>:<native_id>'")
    native_id: str = Field(..., description="Identificador nativo en la plataforma origen")
    platform: Platform
    content_format: ContentFormat
    name: str
    handle: str | None = Field(None, description="@usuario / nombre corto público")
    url: str | None = None
    country: str | None = Field(
        None, description="País declarado por el canal (ISO 3166-1 alfa-2, p. ej. 'AR'). None = no declara país.",
    )

    # --- Métricas de inventario / audiencia ---
    followers: int = Field(..., ge=0, description="Suscriptores (YouTube) o seguidores (TikTok)")
    total_views: int = Field(0, ge=0, description="Vistas históricas acumuladas")
    total_posts: int = Field(0, ge=0, description="Cantidad de videos publicados")

    # --- Métricas de interacción (última ventana muestreada) ---
    raw_interactions: int = Field(0, ge=0, description="Likes + comments (+ shares/saves si aplica)")
    likes: int = 0
    comments: int = 0
    shares: int = 0
    saves: int = 0

    # --- Métricas normalizadas (ver services/analytics/normalizer.py) ---
    normalized_er: float = Field(0.0, description="Engagement rate normalizado, en % (NER)")
    engagement_videos_sampled: int | None = Field(
        None,
        description="YouTube: cantidad de videos recientes sobre los que se calculó el NER "
        "((likes + comentarios) / vistas de esos videos). None = no se pudo muestrear "
        "(NER no disponible para ese canal, no significa engagement cero).",
    )
    recent_video_views: list[int] | None = Field(
        None,
        description="YouTube: vistas de cada video reciente muestreado. None = no se pudo muestrear.",
    )
    tier: ContentTier

    is_mock: bool = Field(
        False,
        description="True si el canal es SIMULADO (modo mock, sin credenciales de la plataforma) "
        "-- nunca mezclar con datos reales en un análisis.",
    )

    fetched_at: datetime = Field(default_factory=datetime.utcnow)


# ─────────────────────────────────────────────────────────────────────────
# Requests
# ─────────────────────────────────────────────────────────────────────────

class ChannelSearchRequest(BaseModel):
    """Payload de POST /api/v1/analyze (Diagrama 1)."""

    query: str = Field(..., min_length=1, max_length=200, description="Tema / palabra clave a buscar")
    platforms: list[Platform] = Field(
        default_factory=lambda: [Platform.YOUTUBE, Platform.TIKTOK],
        description="Plataformas a consultar. 'all' expande a todas las soportadas.",
    )
    limit: int = Field(25, ge=1, le=_settings.MAX_SEARCH_LIMIT, description="Máximo de canales por plataforma")


# ─────────────────────────────────────────────────────────────────────────
# Metadatos de ejecución (compartido por todas las respuestas)
# ─────────────────────────────────────────────────────────────────────────

class ExecutionMeta(BaseModel):
    query: str | None = None
    platforms_requested: list[Platform] = []
    response_time_ms: float
    status: str = "ok"


# ─────────────────────────────────────────────────────────────────────────
# Métricas y benchmarks del medio (referencia de industria por plataforma)
# ─────────────────────────────────────────────────────────────────────────

class PlatformBenchmark(BaseModel):
    """
    Ficha de referencia de industria para una plataforma: la Matriz
    Comparativa de Métricas (ver README) convertida en datos consumibles
    por la API. Son valores estáticos publicados por la industria, no
    calculados sobre la búsqueda actual.
    """

    platform: Platform
    primary_reach_metric: str
    retention_metric: str
    engagement_formula: str
    engagement_benchmark_min_pct: float
    engagement_benchmark_max_pct: float
    typical_posting_frequency: str
    content_lifespan: str
    raw_metric_bias_risk: str


class BenchmarkComparison(BaseModel):
    """Compara el ER promedio observado en una búsqueda contra el rango de industria."""

    platform: Platform
    observed_avg_er: float
    benchmark_min_pct: float
    benchmark_max_pct: float
    status: str = Field(..., description="'below' | 'within' | 'above' del rango de industria")
    delta_from_range_pct: float = Field(
        0.0, description="Qué tan lejos está del borde más cercano del rango, en % relativo (0 si está dentro)"
    )


class BenchmarkResponse(BaseModel):
    meta: ExecutionMeta
    benchmarks: list[PlatformBenchmark]


# ─────────────────────────────────────────────────────────────────────────
# Responses: búsqueda unificada
# ─────────────────────────────────────────────────────────────────────────

class PlatformSummary(BaseModel):
    platform: Platform
    channel_count: int
    total_followers: int
    total_views: int
    avg_normalized_er: float
    benchmark: BenchmarkComparison | None = Field(
        None, description="Comparación del ER promedio observado contra el benchmark de industria"
    )
    mock_data: bool = Field(False, description="True si los canales de esta plataforma son simulados (modo mock)")


class SearchResponse(BaseModel):
    """Respuesta de GET /api/v1/channels/search y POST /api/v1/analyze."""

    meta: ExecutionMeta
    summary_by_platform: list[PlatformSummary]
    channels: list[UnifiedChannel]


# ─────────────────────────────────────────────────────────────────────────
# Responses: descubrimiento "por categoría" (sin mezclar temas entre sí)
# ─────────────────────────────────────────────────────────────────────────

class AnomalyFlag(BaseModel):
    """
    Definida acá arriba (antes de usarse en varios lados: `AnomalyResponse`,
    `PlatformOverview` y `CategoryChannels`) porque Pydantic necesita la
    clase ya declarada al momento de armar cada modelo que la referencia.
    """

    universal_id: str
    name: str
    platform: Platform
    followers: int
    normalized_er: float
    reason: str


class CategoryChannels(BaseModel):
    """Ranking de canales de una única categoría/tópico, ya ordenado por métrica."""

    category: str = Field(..., description="Clave interna de la categoría (ver `label` para el nombre legible)")
    label: str = Field(..., description="Nombre legible de la categoría/tópico")
    channel_count: int
    total_followers: int = Field(0, description="Suma de seguidores de todos los canales de esta categoría")
    avg_normalized_er: float = Field(0.0, description="ER promedio (NER %) de esta categoría")
    anomalies: list[AnomalyFlag] = Field(
        default_factory=list,
        description="Canales de esta categoría con métricas potencialmente infladas (necesita >=4 canales en la categoría para calcularse)",
    )
    channels: list[UnifiedChannel]


class PlatformCategoryBreakdown(BaseModel):
    platform: Platform
    categories: list[CategoryChannels]


class DiscoverByCategoryResponse(BaseModel):
    """Respuesta de GET /api/v1/channels/discover/by-category."""

    meta: ExecutionMeta
    sort_by: str
    platforms: list[PlatformCategoryBreakdown]


# ─────────────────────────────────────────────────────────────────────────
# Responses: motor estadístico
# ─────────────────────────────────────────────────────────────────────────

class DistributionStats(BaseModel):
    """Tendencia central, dispersión y forma para una métrica dada."""

    metric: str
    n: int
    mean: float
    median: float
    min: float
    max: float
    range: float = Field(..., description="max - min")
    p5: float
    p10: float
    p25: float
    p75: float
    p90: float
    p95: float
    iqr: float
    std_dev: float
    coefficient_of_variation: float = Field(
        ..., description="std_dev / mean (0 si mean=0). Permite comparar dispersión entre métricas de distinta escala."
    )
    skewness: float
    kurtosis: float


class DistributionResponse(BaseModel):
    meta: ExecutionMeta
    platform: Platform
    followers: DistributionStats
    normalized_er: DistributionStats
    tier_breakdown: dict[str, int]
    benchmark: BenchmarkComparison | None = None


class InequalityStats(BaseModel):
    platform: Platform
    n: int
    gini_followers: float = Field(..., ge=0, le=1)
    pareto_alpha: float | None = None
    top_10_pct_share: float = Field(..., description="Proporción de seguidores en manos del top 10%")


class InequalityResponse(BaseModel):
    meta: ExecutionMeta
    results: list[InequalityStats]


class CorrelationPair(BaseModel):
    variable_x: str
    variable_y: str
    spearman_rho: float
    pearson_r: float
    n: int
    interpretation: str


class CorrelationResponse(BaseModel):
    meta: ExecutionMeta
    platform: Platform
    correlations: list[CorrelationPair]


class AnomalyResponse(BaseModel):
    meta: ExecutionMeta
    platform: Platform
    flagged: list[AnomalyFlag]
    total_evaluated: int


class AudienceSignal(BaseModel):
    """Un indicio concreto, con el dato que lo dispara."""

    code: str
    label: str
    points: int
    detail: str


class AudienceAssessment(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    universal_id: str
    name: str
    handle: str | None = None
    url: str | None = None
    platform: Platform
    followers: int
    score: int = Field(description="0 a 100. Mide cuánto conviene revisar el canal, no una probabilidad de fraude.")
    level: str = Field(description="sin_senales | leve | revisar | alta | datos_insuficientes")
    signals: list[AudienceSignal]
    signals_evaluated: int = Field(description="Cuántas señales se pudieron calcular")
    signals_unavailable: list[str] = Field(description="Señales sin datos: no cuentan a favor ni en contra")
    is_mock: bool


class AudienceIntegrityResponse(BaseModel):
    meta: ExecutionMeta
    platform: Platform
    total_evaluated: int
    channels: list[AudienceAssessment] = Field(description="De mayor a menor puntaje")
    mock_data: bool
    disclaimer: str


class TrackedAudienceResponse(BaseModel):
    meta: ExecutionMeta
    tracked_channel_id: int
    assessment: AudienceAssessment
    snapshots_used: int
    disclaimer: str


# ─────────────────────────────────────────────────────────────────────────
# Response: overview cross-platform (todo-en-uno)
# ─────────────────────────────────────────────────────────────────────────

class PlatformOverview(BaseModel):
    """
    Consolida, para una plataforma, todo lo que hoy se sirve por separado
    en /distribution, /inequality, /correlation y /anomalies — más el
    benchmark de industria. Los sub-análisis que requieren un mínimo de
    observaciones (correlación >=3, anomalías >=4) se omiten (None / [])
    en vez de hacer fallar la respuesta completa cuando la cohorte es chica.
    """

    platform: Platform
    channel_count: int
    followers: DistributionStats | None = None
    normalized_er: DistributionStats | None = None
    tier_breakdown: dict[str, int] = {}
    inequality: InequalityStats | None = None
    correlations: list[CorrelationPair] = []
    anomalies: list[AnomalyFlag] = []
    benchmark: BenchmarkComparison | None = None


class OverviewResponse(BaseModel):
    meta: ExecutionMeta
    platforms: list[PlatformOverview]


# ─────────────────────────────────────────────────────────────────────────
# Catálogo de canales: tipos/taxonomía (YouTube + propios) y cantidades
# ─────────────────────────────────────────────────────────────────────────

class ChannelTypeCreate(BaseModel):
    """Payload de POST /api/v1/catalog/types — crear un tipo de canal propio."""

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] = Field(
        ..., description="Nombre del tipo (ej: 'Finanzas personales')",
    )
    description: str | None = Field(None, max_length=500)


class ChannelTypeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    slug: str
    description: str | None = None
    is_custom: bool = Field(..., description="True = tipo propio creado a mano; False = categoría nativa de YouTube")
    created_at: datetime


class ChannelTypeListResponse(BaseModel):
    meta: ExecutionMeta
    types: list[ChannelTypeOut]


class SetChannelTypeRequest(BaseModel):
    """Payload de PATCH /api/v1/catalog/channels/{tracked_id}/type."""

    channel_type_id: int | None = Field(None, ge=0, le=MAX_DB_ID, description="null = quitar el tipo asignado")


class ChannelTypeCount(BaseModel):
    """Cuántos canales trackeados hay de un tipo dado (o sin tipo asignado)."""

    channel_type: ChannelTypeOut | None = Field(None, description="None = canales sin tipo asignado todavía")
    channel_count: int


class CatalogSummaryResponse(BaseModel):
    """Respuesta de GET /api/v1/catalog/summary — cantidades por tipo de canal."""

    meta: ExecutionMeta
    total_channels: int
    by_type: list[ChannelTypeCount]


class ChannelTypeStock(BaseModel):
    """Stock de canales activos de un tipo y cuántos tuvieron foto en cada día de la ventana."""

    channel_type: ChannelTypeOut | None = Field(None, description="None = canales sin tipo asignado todavía")
    channel_count: int
    last_snapshot_date: date | None = Field(None, description="Día de la foto más reciente de algún canal de este tipo")
    snapshots_by_date: list[int] = Field(..., description="Canales con foto por día, alineado con `dates`")


class CountryCount(BaseModel):
    """Cuántos canales activos son de un país (declarado o estimado; None = ninguno de los dos)."""

    country: str | None = Field(None, description="ISO 3166-1 alfa-2; None = sin país declarado ni estimado")
    channel_count: int
    estimated_count: int = Field(
        0, description="Cuántos de `channel_count` no declaran país y se cuentan por el país estimado",
    )


class CatalogStockResponse(BaseModel):
    """Respuesta de GET /api/v1/catalog/stock — stock por tipo y actualización diaria."""

    meta: ExecutionMeta
    country_filter: str | None = Field(
        None, description="País por el que se filtró la tabla ('none' = sin país declarado ni estimado); None = todos",
    )
    by_country: list[CountryCount] = Field(
        ..., description="Stock de canales activos por país, siempre sobre TODOS los canales (no se filtra)",
    )
    total_channels: int
    dates: list[date] = Field(..., description="Días de la ventana, del más reciente al más viejo")
    rows: list[ChannelTypeStock]
    totals_by_date: list[int] = Field(..., description="Total de canales con foto por día, alineado con `dates`")
    latest_snapshot_date: date | None
    latest_snapshot_count: int = Field(..., description="Canales activos con foto en `latest_snapshot_date`")
    days_since_last_snapshot: int | None
    last_fetched_at: datetime | None


# ─────────────────────────────────────────────────────────────────────────
# Seguimiento diario: canales trackeados + snapshots (worker diario)
# ─────────────────────────────────────────────────────────────────────────

class TrackedChannelCreate(BaseModel):
    """Payload de POST /api/v1/tracking/channels."""

    platform: Platform = Field(..., description="youtube | tiktok")
    identifier: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] = Field(
        ...,
        description="ID nativo del canal (p. ej. 'UCxxxx' en YouTube) o @handle",
    )
    label: str | None = Field(None, max_length=200, description="Etiqueta propia, opcional (ej: 'Competidor A')")
    channel_type_id: int | None = Field(
        None, ge=0, le=MAX_DB_ID, description="Id de un tipo de canal ya existente (ver GET /catalog/types)",
    )
    channel_type_name: str | None = Field(
        None, max_length=120,
        description=(
            "Alternativa a `channel_type_id`: nombre de un tipo de canal. Si ya existe (comparación "
            "case-insensitive) se reusa; si no, se crea uno propio de una. Pensado para el botón "
            "'+ Seguir' de 'Por categoría', que ya conoce el nombre de la categoría de YouTube. "
            "Se ignora si `channel_type_id` viene seteado."
        ),
    )

    @field_validator("platform")
    @classmethod
    def _una_sola_plataforma(cls, value: Platform) -> Platform:
        if value == Platform.ALL:
            raise ValueError("elegí youtube o tiktok: un canal es de una sola plataforma")
        return value


class ChannelSnapshotOut(BaseModel):
    snapshot_date: date
    followers: int
    total_views: int
    total_posts: int
    normalized_er: float | None = Field(None, description="NER en %. None = no se pudo medir ese día, no es interacción cero")
    tier: str


class TrackedChannelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    platform: Platform
    native_id: str
    handle: str | None = None
    label: str | None = None
    name: str | None = None
    url: str | None = None
    country: str | None = Field(None, description="País declarado por el canal (ISO alfa-2). None = no declara.")
    country_estimated: str | None = Field(
        None, description="País estimado por tendencias, solo si no declara país (ISO alfa-2). No es un dato del canal.",
    )
    active: bool
    created_at: datetime
    latest_snapshot: ChannelSnapshotOut | None = None
    channel_type: ChannelTypeOut | None = None


class TrackedChannelListResponse(BaseModel):
    meta: ExecutionMeta
    channels: list[TrackedChannelOut]


class ChannelHistoryResponse(BaseModel):
    meta: ExecutionMeta
    channel: TrackedChannelOut
    snapshots: list[ChannelSnapshotOut]


class DailyJobResultOut(BaseModel):
    meta: ExecutionMeta
    channels_evaluated: int
    snapshots_created: int
    snapshots_updated: int
    errors: list[str]


class BulkTrackCategoryResult(BaseModel):
    """Desglose por categoría/tema de un POST /tracking/discover-and-track."""

    platform: Platform
    category: str = Field(..., description="Clave interna de la categoría (ver `label` para el nombre legible)")
    label: str
    channels_found: int = Field(..., description="Canales que trajo el descubrimiento en esta categoría")
    channels_tracked: int = Field(..., description="De esos, cuántos se agregaron/reactivaron al seguimiento")


class BulkTrackResponse(BaseModel):
    """Respuesta de POST /api/v1/tracking/discover-and-track."""

    meta: ExecutionMeta
    total_limit: int
    total_tracked: int
    by_category: list[BulkTrackCategoryResult]
    errors: list[str] = Field(
        default_factory=list,
        description="Un canal individual que falló no aborta el resto del lote — queda listado acá.",
    )


# ─────────────────────────────────────────────────────────────────────────
# Autenticación y planes de suscripción (free / única / mensual / premium)
# ─────────────────────────────────────────────────────────────────────────

# Regex simple de formato de email (evita agregar `email-validator` como
# dependencia solo para esta validación básica de shape).
_EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class UserRegisterRequest(BaseModel):
    """Payload de POST /api/v1/auth/register. Toda cuenta nueva arranca en plan 'free'."""

    email: str = Field(..., min_length=5, max_length=255, pattern=_EMAIL_PATTERN)
    password: str = Field(..., min_length=8, max_length=200, description="Mínimo 8 caracteres")


class UserLoginRequest(BaseModel):
    """Payload de POST /api/v1/auth/login."""

    email: str = Field(..., min_length=5, max_length=255)
    password: str = Field(..., min_length=1, max_length=200)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    plan: str
    plan_active_until: datetime | None = None
    report_credits: int
    unica_access_until: datetime | None = None
    is_admin: bool
    has_full_stats_access: bool
    has_premium_access: bool


class TokenResponse(BaseModel):
    """Respuesta de /auth/register y /auth/login: token de sesión + datos del usuario."""

    access_token: str
    token_type: str = "bearer"
    user: UserOut


class AdminSetPlanRequest(BaseModel):
    """
    Payload de POST /api/v1/auth/admin/set-plan — protegido con
    `X-Admin-Token` (igual que `/tracking/*`). Simula manualmente un
    alta/cambio de plan sin pasarela de pago real conectada.
    """

    email: str = Field(..., min_length=5, max_length=255)
    plan: Plan
    active_days: int | None = Field(
        None, ge=1, le=3650, description="Vigencia en días para 'mensual'/'premium' (default 30 si se omite)",
    )
    add_report_credits: int | None = Field(
        None, ge=1, le=1000, description="Créditos de reporte a sumar para 'unica' (default 1 si se omite)",
    )


# ─────────────────────────────────────────────────────────────────────────
# Premium: proyecciones de tendencia y recomendaciones por métrica
# ─────────────────────────────────────────────────────────────────────────

class ProjectionPoint(BaseModel):
    weeks_ahead: int
    projected_date: date
    projected_value: float


class MetricProjection(BaseModel):
    field: str
    history_points: int
    weekly_trend: float
    projections: list[ProjectionPoint]
    confidence_note: str


class ChannelProjectionResponse(BaseModel):
    meta: ExecutionMeta
    tracked_channel_id: int
    projections: list[MetricProjection]


class RecommendationItem(BaseModel):
    metric: str
    priority: str
    finding: str
    recommendation: str


class ChannelRecommendationResponse(BaseModel):
    meta: ExecutionMeta
    tracked_channel_id: int
    recommendations: list[RecommendationItem]


class CausalWeek(BaseModel):
    start: date = Field(description="Lunes de la semana")
    channels: int = Field(description="Canales con dato esa semana")
    usable: bool


class CausalExclusions(BaseModel):
    """Semanas de canal descartadas, por motivo."""

    missing_photo: int
    small_channel: int
    fewer_videos: int
    fewer_views: int


class CausalStatusResponse(BaseModel):
    min_weeks: int
    usable_weeks: int
    missing_weeks: int
    expected_date: date | None = Field(description="Cuándo se llegaría al mínimo sin perder semanas")
    channels: int
    weeks: list[CausalWeek]
    stale_days: list[date]
    excluded: CausalExclusions
