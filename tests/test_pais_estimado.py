"""
País estimado de los canales que no declaran país: el país de las tendencias de YouTube donde
más aparecen sus videos. Va a `country_estimated`, nunca pisa `country`, y el stock por país lo
cuenta aparte (`estimated_count`).
"""
from collections import Counter

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db.session as db_session
import app.services.collectors.youtube as youtube_module
from app.core.config import Settings
from app.db.models import Base
from app.models.domain import Platform
from app.services.collectors.youtube import YouTubeCollector
from app.services.tracked_channels import (
    create_tracked,
    estimate_missing_countries,
    list_tracked,
    pick_estimated_country,
    stock_by_country,
)
from scripts import levantar_canales as lc


@pytest_asyncio.fixture
async def factory(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", connect_args={"check_same_thread": False})
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_session, "async_session_factory", session_factory)

    async def _no_init():
        return None

    monkeypatch.setattr(db_session, "init_db", _no_init)
    yield session_factory
    await engine.dispose()


def _fake_regions(monkeypatch, regions: dict[str, Counter]):
    async def fake(self, region_codes=None):
        return regions

    monkeypatch.setattr(YouTubeCollector, "trending_regions_by_channel", fake)


async def _canal(session, native_id, country=None):
    tracked = await create_tracked(session, Platform.YOUTUBE, native_id, None, None, native_id, None)
    tracked.country = country
    await session.commit()
    return tracked


@pytest.mark.parametrize(
    ("regions", "esperado"),
    [
        (Counter({"AR": 3, "MX": 1}), "AR"),
        (Counter({"CL": 1}), "CL"),
        (Counter({"AR": 2, "MX": 2}), None),  # empate: no se adivina
        (Counter(), None),
        (None, None),
    ],
)
def test_pick_estimated_country(regions, esperado):
    assert pick_estimated_country(regions) == esperado


async def test_estima_solo_los_sin_pais_y_no_pisa_el_declarado(factory, monkeypatch):
    _fake_regions(monkeypatch, {
        "UC_ar": Counter({"AR": 4, "US": 1}),
        "UC_declarado": Counter({"MX": 5}),
        "UC_empate": Counter({"PE": 1, "CO": 1}),
    })
    async with factory() as session:
        await _canal(session, "UC_ar")
        await _canal(session, "UC_declarado", country="ES")
        await _canal(session, "UC_empate")
        await _canal(session, "UC_fuera_de_tendencias")
        result = await estimate_missing_countries(session)
        by_id = {t.native_id: t for t in await list_tracked(session)}

    assert (result.candidates, result.estimated) == (3, 1)
    assert result.by_country == Counter({"AR": 1})
    assert by_id["UC_ar"].country is None and by_id["UC_ar"].country_estimated == "AR"
    assert by_id["UC_declarado"].country == "ES" and by_id["UC_declarado"].country_estimated is None
    assert by_id["UC_empate"].country_estimated is None
    assert by_id["UC_fuera_de_tendencias"].country_estimated is None


async def test_sin_candidatos_no_consulta_la_api(factory, monkeypatch):
    async def explota(self, region_codes=None):
        raise AssertionError("no debería consultar la API")

    monkeypatch.setattr(YouTubeCollector, "trending_regions_by_channel", explota)
    async with factory() as session:
        await _canal(session, "UC_es", country="ES")
        result = await estimate_missing_countries(session)
    assert (result.candidates, result.estimated) == (0, 0)


async def test_stock_por_pais_suma_estimados_aparte(factory, monkeypatch):
    _fake_regions(monkeypatch, {"UC_est": Counter({"AR": 2})})
    async with factory() as session:
        await _canal(session, "UC_decl", country="AR")
        await _canal(session, "UC_est")
        await _canal(session, "UC_nada")
        await estimate_missing_countries(session)
        rows = await stock_by_country(session)

    assert rows == [
        {"country": "AR", "channel_count": 2, "estimated_count": 1},
        {"country": None, "channel_count": 1, "estimated_count": 0},
    ]


async def test_la_busqueda_semanal_estima_y_guarda_aunque_ya_este_completa(factory, monkeypatch, tmp_path):
    out = tmp_path / "o"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.delenv("RESUMEN_PATH", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(lc, "get_settings", lambda: Settings(
        _env_file=None, YOUTUBE_API_KEY="clave", USE_MOCK_DATA_IF_NO_CREDENTIALS=False,
    ))
    _fake_regions(monkeypatch, {"UC_uy": Counter({"UY": 1})})
    async with factory() as session:
        await _canal(session, "UC_uy")

    assert await lc.run_discovery(target=1) == lc.EXIT_OK
    text = out.read_text(encoding="utf-8")
    assert "resultado=completo" in text and "guardar=true" in text


async def test_el_colector_cuenta_videos_por_pais(monkeypatch):
    monkeypatch.setattr(youtube_module.settings, "YOUTUBE_API_KEY", "fake-key")
    monkeypatch.setattr(youtube_module.settings, "DISCOVER_PAGES_PER_REGION_CATEGORY", 1)
    monkeypatch.setattr(youtube_module, "DISCOVER_CATEGORY_IDS", ["10"])
    trending = {"AR": ["UC_a", "UC_a", "UC_b"], "MX": ["UC_b"]}

    def handler(request: httpx.Request) -> httpx.Response:
        region = request.url.params["regionCode"]
        return httpx.Response(200, json={"items": [{"snippet": {"channelId": c}} for c in trending[region]]})

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=transport, **kw))

    counts = await YouTubeCollector().trending_regions_by_channel(["AR", "MX"])
    assert counts == {"UC_a": Counter({"AR": 2}), "UC_b": Counter({"AR": 1, "MX": 1})}


async def test_sin_credenciales_no_inventa_paises():
    assert await YouTubeCollector().trending_regions_by_channel(["AR"]) == {}
