"""
Búsqueda semanal de canales nuevos (`levantar_canales.py --descubrir-hasta N` y
`descubrimiento-canales.yml`): suma solo canales que no están en la base, hasta el objetivo,
sin reactivar los dados de baja. Corre en modo mock (ver `conftest.py`) sobre un SQLite en
memoria, sin tocar la base real.
"""
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.db.session as db_session
from app.core.config import Settings
from app.db.models import Base
from app.models.domain import Platform
from app.services.tracked_channels import (
    create_tracked,
    deactivate_tracked,
    discover_and_track_channels,
    list_tracked,
)
from scripts import levantar_canales as lc
from scripts import notificar_mail as nm

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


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


@pytest.fixture
def outputs(monkeypatch, tmp_path):
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.delenv("RESUMEN_PATH", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    # `run_discovery` exige configuración "real"; los colectores siguen en mock por conftest.
    monkeypatch.setattr(lc, "get_settings", lambda: Settings(
        _env_file=None, YOUTUBE_API_KEY="clave", USE_MOCK_DATA_IF_NO_CREDENTIALS=False,
    ))
    return out


async def test_only_new_saltea_los_que_ya_estan_y_no_reactiva_bajas(factory):
    async with factory() as session:
        first = await discover_and_track_channels(session, Platform.YOUTUBE, total_limit=6)
        tracked = await list_tracked(session)
        assert len(tracked) == first.total_tracked == 6
        await deactivate_tracked(session, tracked[0].id)

        second = await discover_and_track_channels(session, Platform.YOUTUBE, total_limit=4, only_new=True)
        all_tracked = await list_tracked(session, active_only=False)
        active = await list_tracked(session, active_only=True)

    assert second.total_tracked == 4  # los 4 cuentan como nuevos, no como re-altas
    assert len(all_tracked) == 10
    assert len(active) == 9  # el dado de baja sigue de baja
    assert len({t.native_id for t in all_tracked}) == 10


async def test_run_discovery_completa_hasta_el_objetivo(factory, outputs):
    async with factory() as session:
        await create_tracked(session, Platform.YOUTUBE, "UC_mock_semilla", "@semilla", None, None, None)

    assert await lc.run_discovery(target=8) == lc.EXIT_OK

    async with factory() as session:
        assert len(await list_tracked(session, active_only=True)) == 8
    text = outputs.read_text(encoding="utf-8")
    assert "resultado=descubiertos" in text and "guardar=true" in text


async def test_run_discovery_no_consulta_si_ya_llego(factory, outputs):
    async with factory() as session:
        for i in range(3):
            await create_tracked(session, Platform.YOUTUBE, f"UC_mock_c{i}", f"@c{i}", None, None, None)

    assert await lc.run_discovery(target=3) == lc.EXIT_OK
    text = outputs.read_text(encoding="utf-8")
    assert "resultado=completo" in text and "guardar" not in text


async def test_run_discovery_se_niega_con_base_vacia(factory, outputs):
    assert await lc.run_discovery(target=10) == lc.EXIT_EMPTY_DATABASE


async def test_run_discovery_se_niega_sin_configuracion_real(monkeypatch):
    monkeypatch.setattr(lc, "get_settings", lambda: Settings(_env_file=None, YOUTUBE_API_KEY=None))
    assert await lc.run_discovery(target=10) == lc.EXIT_UNSAFE_CONFIG


def test_la_foto_diaria_tambien_marca_guardar(monkeypatch, tmp_path):
    out = tmp_path / "o"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    lc._write_outputs("x", "tomada")
    lc._write_outputs("x", "ya_estaba")
    assert out.read_text(encoding="utf-8").count("guardar=true") == 1


@pytest.mark.parametrize(
    ("estado", "foto", "texto"),
    [
        ("success", "descubiertos", "canales nuevos agregados"),
        ("success", "completo", "objetivo"),
        ("failure", "", "FALLÓ"),
    ],
)
def test_asunto_del_mail_de_busqueda(estado, foto, texto):
    subject = nm.build_subject(estado, "descubrimiento", foto)
    assert "Búsqueda semanal de canales" in subject and texto in subject


def test_cuerpo_del_mail_de_busqueda_fallida():
    body = nm.build_body("failure", "", "", "descubrimiento")
    assert "foto diaria no se ve afectada" in body


def test_workflow_semanal_reusa_el_principal():
    semanal = (WORKFLOWS / "descubrimiento-canales.yml").read_text(encoding="utf-8")
    principal = (WORKFLOWS / "levantamiento-canales.yml").read_text(encoding="utf-8")
    assert "uses: ./.github/workflows/levantamiento-canales.yml" in semanal
    assert "modo: descubrimiento" in semanal
    assert 'cron: "17 11 * * 0"' in semanal
    assert "objetivo_canales: ${{ format('{0}', inputs.objetivo_canales || 2000) }}" in semanal
    assert '--descubrir-hasta "$OBJETIVO_CANALES"' in principal


def test_regiones_por_default_incluyen_latam():
    regions = Settings(_env_file=None).DISCOVER_REGION_CODES
    assert regions == ["AR", "MX", "ES", "US", "CO", "CL", "PE", "UY"]


async def test_respaldo_avisa_dias_sin_foto_con_la_base_real(factory, outputs):
    """La consulta de huecos de `run()` contra una base: hoy ya está, falta un día de la semana."""
    from datetime import date, timedelta

    from app.db.models import ChannelMetricSnapshot

    today = date.today()
    async with factory() as session:
        tracked = await create_tracked(session, Platform.YOUTUBE, "UC_mock_hueco", "@hueco", None, None, None)
        for back in (0, 1, 2, 4, 5):  # falta el día de hace 3 días
            session.add(ChannelMetricSnapshot(
                tracked_channel_id=tracked.id, snapshot_date=today - timedelta(days=back), normalized_er=2.0,
            ))
        await session.commit()

    assert await lc.run(only_if_missing=True) == lc.EXIT_OK
    text = outputs.read_text(encoding="utf-8")
    assert "resultado=ya_estaba" in text
    assert f"dias_sin_foto={(today - timedelta(days=3)).isoformat()}\n" in text
