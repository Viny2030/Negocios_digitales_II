"""
Fallas de la foto diaria: errores pasajeros de YouTube, interacción que no se pudo medir, errores de
base y retención. YouTube se simula con `httpx.MockTransport` (sin red ni cuota).
"""
from datetime import date, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db.session as db_session
import app.services.collectors.youtube as youtube_module
import app.services.worker as worker_module
from app.core import quota
from app.core.exceptions import PlatformAPIError, QuotaExceededError, QuotaReservedError
from app.db.models import Base, ChannelMetricSnapshot, TrackedChannel
from app.models.domain import Platform
from app.services.analytics.normalizer import normalize_channels
from app.services.collectors.youtube import YouTubeCollector
from app.services.tracked_channels import save_snapshots, upsert_snapshot_from_channel
from app.services.worker import run_daily_snapshot

QUOTA_403 = httpx.Response(403, text='{"error": {"errors": [{"reason": "quotaExceeded"}]}}')
RATE_403 = httpx.Response(403, text='{"error": {"message": "Quota exceeded per minute", "errors": [{"reason": "rateLimitExceeded"}]}}')


def ids(n: int) -> list[str]:
    return [f"UC{i:022d}" for i in range(n)]


class FakeYouTube:
    """Un video por canal con NER 5%. `fail(endpoint, params)` devuelve la falla a simular, o None."""

    def __init__(self):
        self.calls: list[str] = []
        self.fail = lambda endpoint, params: None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        endpoint, params = request.url.path.rsplit("/", 1)[-1], request.url.params
        self.calls.append(endpoint)
        failure = self.fail(endpoint, params)
        if isinstance(failure, Exception):
            raise failure
        if failure is not None:
            return failure
        if endpoint == "channels":
            return httpx.Response(200, json={"items": [
                {"id": c, "snippet": {"title": c}, "statistics": {
                    "subscriberCount": "1000", "viewCount": "50000", "videoCount": "10"}}
                for c in params["id"].split(",")
            ]})
        if endpoint == "playlistItems":
            return httpx.Response(200, json={"items": [{"contentDetails": {"videoId": "v" + params["playlistId"][2:]}}]})
        return httpx.Response(200, json={"items": [
            {"id": v, "statistics": {"viewCount": "1000", "likeCount": "40", "commentCount": "10"}}
            for v in params["id"].split(",")
        ]})


@pytest.fixture
def youtube(monkeypatch):
    fake = FakeYouTube()
    monkeypatch.setattr(youtube_module.settings, "YOUTUBE_API_KEY", "clave-falsa")
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(fake), **kw))
    return fake


@pytest_asyncio.fixture
async def db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_session, "async_session_factory", factory)
    yield factory
    await engine.dispose()


async def track(db, native_ids: list[str]) -> None:
    async with db() as session:
        session.add_all([
            TrackedChannel(platform="youtube", native_id=n, active=True) for n in native_ids
        ])
        await session.commit()


async def photos(db) -> dict[str, ChannelMetricSnapshot]:
    async with db() as session:
        rows = await session.execute(
            select(TrackedChannel.native_id, ChannelMetricSnapshot)
            .join(ChannelMetricSnapshot, ChannelMetricSnapshot.tracked_channel_id == TrackedChannel.id)
        )
        return dict(rows.tuples().all())


def fail_times(endpoint: str, times: int, failure):
    left = [times]

    def fail(current, params):
        if current == endpoint and left[0]:
            left[0] -= 1
            return failure
        return None

    return fail


# --- BUG-01: reintentos y tolerancia por lote ---


@pytest.mark.parametrize("failure", [httpx.Response(500), RATE_403, httpx.ConnectTimeout("lento")])
async def test_falla_pasajera_se_reintenta(youtube, db, failure):
    await track(db, ids(120))
    youtube.fail = fail_times("channels", 2, failure)
    result = await run_daily_snapshot()
    assert (result.snapshots_created, result.errors) == (120, [])


async def test_un_lote_caido_no_deja_sin_foto_a_los_demas(youtube, db):
    await track(db, ids(120))
    lost = ids(120)[50]
    youtube.fail = lambda e, p: httpx.Response(500) if e == "channels" and lost in p["id"] else None
    result = await run_daily_snapshot()
    assert result.snapshots_created == 70
    assert len(result.errors) == 1 and "50 canales sin foto" in result.errors[0]


async def test_cuota_diaria_agotada_no_se_reintenta(youtube):
    youtube.fail = lambda e, p: QUOTA_403
    with pytest.raises(QuotaExceededError):
        await YouTubeCollector().get_channels_batch(ids(120))
    assert youtube.calls == ["channels"]


async def test_api_caida_deja_de_consultar(youtube):
    youtube.fail = lambda e, p: httpx.Response(503)
    with pytest.raises(PlatformAPIError):
        await YouTubeCollector().get_channels_batch(ids(1000))
    assert len(youtube.calls) == 5 * youtube_module.settings.HTTP_MAX_ATTEMPTS


# --- BUG-02: interacción que no se pudo medir ---


async def test_un_canal_sin_medir_no_arrastra_a_los_demas(youtube, db):
    await track(db, ids(3))
    bad = ids(3)[1]
    youtube.fail = lambda e, p: httpx.Response(500) if p.get("playlistId") == "UU" + bad[2:] else None
    result = await run_daily_snapshot()
    saved = await photos(db)
    assert {n: s.has_engagement for n, s in saved.items()} == {n: n != bad for n in ids(3)}
    assert saved[ids(3)[0]].normalized_er == pytest.approx(5.0)
    assert saved[ids(3)[0]].engagement_videos_sampled == 1
    assert len(result.errors) == 1 and "1 canales con foto pero sin dato de interacción" in result.errors[0]


async def test_cuota_agotada_a_mitad_se_informa_y_no_pisa_lo_medido(youtube, db):
    await track(db, ids(3))
    await run_daily_snapshot()
    youtube.fail = lambda e, p: QUOTA_403 if e == "playlistItems" else None
    result = await run_daily_snapshot()
    assert result.snapshots_updated == 3
    assert "3 canales con foto pero sin dato de interacción" in result.errors[0]
    assert all(s.normalized_er == pytest.approx(5.0) for s in (await photos(db)).values())


# --- BUG-03: guardado por lotes ---


def unified(native_ids):
    raw = [{"id": n, "snippet": {"title": n}, "statistics": {"subscriberCount": "10", "viewCount": "10", "videoCount": "1"}}
           for n in native_ids]
    return normalize_channels(raw, Platform.YOUTUBE)


async def test_un_error_de_base_solo_pierde_ese_canal(db):
    await track(db, ids(5))
    channels = unified(ids(5))
    channels[2].followers = object()  # la base no lo puede guardar
    async with db() as session:
        saved = await save_snapshots(session, list(zip(range(1, 6), channels, strict=True)))
    assert saved.created == 4
    assert [tracked_id for tracked_id, _ in saved.errors] == [3]
    assert set(await photos(db)) == set(ids(5)) - {ids(5)[2]}


# --- SEG-01: retención ---


@pytest.mark.parametrize(("days", "left"), [(None, 3), (30, 2)])
async def test_retencion_solo_borra_si_se_configura(youtube, db, monkeypatch, days, left):
    await track(db, ids(1))
    async with db() as session:
        for age in (31, 30):
            await upsert_snapshot_from_channel(session, 1, unified(ids(1))[0], date.today() - timedelta(days=age))
    monkeypatch.setattr(worker_module.get_settings(), "SNAPSHOT_RETENTION_DAYS", days)
    result = await run_daily_snapshot()
    async with db() as session:
        assert (await session.execute(select(func.count(ChannelMetricSnapshot.id)))).scalar_one() == left
    assert result.snapshots_deleted == 3 - left


# --- SEG-02: reserva de cuota ---


def test_tope_de_usuarios_no_alcanza_a_la_foto(monkeypatch):
    monkeypatch.setattr(quota.settings, "YOUTUBE_DAILY_QUOTA_UNITS", 10)
    monkeypatch.setattr(quota.settings, "YOUTUBE_RESERVED_UNITS", 5)
    monkeypatch.setattr(quota.settings, "USER_DAILY_QUOTA_UNITS", 3)
    quota.set_caller(1)
    for _ in range(3):
        quota.spend("videos")
    with pytest.raises(QuotaReservedError, match="tu máximo"):
        quota.spend("videos")
    quota.set_caller(2)
    quota.spend("videos")
    quota.spend("videos")
    with pytest.raises(QuotaReservedError, match="todos los usuarios"):
        quota.spend("videos")
    quota.spend("search")  # cupo aparte
    quota._caller.set(None)  # el worker
    for _ in range(50):
        quota.spend("videos")


async def test_usuario_sin_cuota_recibe_429_y_no_una_lista_vacia(youtube, monkeypatch):
    monkeypatch.setattr(quota.settings, "USER_DAILY_QUOTA_UNITS", 0)
    quota.set_caller(1)
    with pytest.raises(QuotaReservedError) as exc:
        await YouTubeCollector().discover(limit=10)
    assert exc.value.status_code == 429
    assert youtube.calls == []


@pytest.fixture
def lc(youtube, db, monkeypatch):
    """`scripts.levantar_canales` con la configuración real simulada."""
    import scripts.levantar_canales as module

    async def nada():
        return None

    monkeypatch.setattr(db_session, "init_db", nada)
    monkeypatch.setattr(youtube_module.settings, "USE_MOCK_DATA_IF_NO_CREDENTIALS", False)
    for name in ("RESUMEN_PATH", "GITHUB_STEP_SUMMARY", "GITHUB_OUTPUT"):
        monkeypatch.delenv(name, raising=False)
    return module


async def test_respaldo_completa_una_foto_sin_interaccion(youtube, db, lc):
    """`--solo-si-falta` no da por hecha una foto a la que le falta la interacción."""
    await track(db, ids(3))
    youtube.fail = lambda e, p: QUOTA_403 if e == "playlistItems" else None
    assert await lc.run() == lc.EXIT_OK
    youtube.fail = lambda e, p: None
    assert await lc.run(only_if_missing=True) == lc.EXIT_OK
    assert all(s.normalized_er == pytest.approx(5.0) for s in (await photos(db)).values())
    youtube.calls.clear()
    assert await lc.run(only_if_missing=True) == lc.EXIT_OK
    assert youtube.calls == []


@pytest.mark.parametrize(("hours_ago", "taken"), [(4.6, False), (13.7, False), (18, True)])
async def test_respaldo_demorado_no_copia_la_foto_de_anoche(youtube, db, lc, hours_ago, taken):
    """GitHub arrancó el respaldo de las 22:53 UTC a las 00:34: la fecha es otra, pero los datos son los mismos."""
    async def count():
        async with db() as session:
            return (await session.execute(select(func.count()).select_from(ChannelMetricSnapshot))).scalar_one()

    await track(db, ids(3))
    assert await lc.run() == lc.EXIT_OK
    async with db() as session:
        await session.execute(update(ChannelMetricSnapshot).values(
            snapshot_date=date.today() - timedelta(days=1), fetched_at=datetime.utcnow() - timedelta(hours=hours_ago),
        ))
        await session.commit()
    youtube.calls.clear()
    assert await lc.run(only_if_missing=True) == lc.EXIT_OK
    assert (await count(), bool(youtube.calls)) == ((6, True) if taken else (3, False))
    assert await lc.run() == lc.EXIT_OK  # el principal la toma siempre
    assert await count() == 6
