"""
Pedidos mal formados: tienen que responder con un error claro, nunca con un 500 ni guardando datos rotos.
"""
import asyncio

import pytest

import app.api.v1.endpoints.auth as auth_module
from tests.test_catalog import _track_channel, client  # noqa: F401 - fixture reutilizada

A = "/api/v1"
ENORME = 10**30


def _crear_tipo(client, nombre):  # noqa: F811
    return client.post(f"{A}/catalog/types", json={"name": nombre})


@pytest.mark.parametrize("semanas", ["abc", "1,x", "0", "-3", "99999", ",".join(["1"] * 100)])
def test_semanas_a_proyectar_invalidas(client, semanas):  # noqa: F811
    canal = _track_channel(client)
    r = client.get(f"{A}/premium/channels/{canal['id']}/projections", params={"weeks_ahead": semanas},
                   headers=_premium(client))
    assert r.status_code == 422, r.text
    assert "weeks_ahead" in r.text


def _premium(client) -> dict:  # noqa: F811
    r = client.post(f"{A}/auth/register", json={"email": "p@empresa.com", "password": "clave-larga-1"})
    token = r.json()["access_token"]
    client.post(f"{A}/auth/admin/set-plan", json={"email": "p@empresa.com", "plan": "premium"})
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("metodo,ruta", [
    ("GET", "/tracking/channels/{}/history"),
    ("GET", "/tracking/channels/{}/audience-integrity"),
    ("DELETE", "/tracking/channels/{}"),
    ("DELETE", "/catalog/types/{}"),
])
def test_id_enorme_en_la_ruta(client, metodo, ruta):  # noqa: F811
    r = client.request(metodo, A + ruta.format(ENORME))
    assert r.status_code == 422, r.text


@pytest.mark.parametrize("ruta", ["projections", "recommendations"])
def test_id_enorme_en_premium(client, ruta):  # noqa: F811
    r = client.get(f"{A}/premium/channels/{ENORME}/{ruta}", headers=_premium(client))
    assert r.status_code == 422, r.text


def test_id_de_tipo_enorme_en_el_cuerpo(client):  # noqa: F811
    canal = _track_channel(client)
    alta = client.post(f"{A}/tracking/channels",
                       json={"platform": "youtube", "identifier": "@x", "channel_type_id": ENORME})
    cambio = client.patch(f"{A}/catalog/channels/{canal['id']}/type", json={"channel_type_id": ENORME})
    assert (alta.status_code, cambio.status_code) == (422, 422)


def test_alta_con_tipo_inexistente_no_guarda_el_canal(client):  # noqa: F811
    r = client.post(f"{A}/tracking/channels",
                    json={"platform": "youtube", "identifier": "@x", "channel_type_id": 99999})
    assert r.status_code == 404, r.text
    assert client.get(f"{A}/tracking/channels").json()["channels"] == []


def test_alta_con_plataforma_all(client):  # noqa: F811
    r = client.post(f"{A}/tracking/channels", json={"platform": "all", "identifier": "@x"})
    assert r.status_code == 422, r.text


def test_identificador_en_blanco(client):  # noqa: F811
    r = client.post(f"{A}/tracking/channels", json={"platform": "youtube", "identifier": "   "})
    assert r.status_code == 422, r.text


def test_nombre_de_tipo_en_blanco(client):  # noqa: F811
    assert _crear_tipo(client, "   ").status_code == 422


def test_nombres_distintos_con_el_mismo_identificador(client):  # noqa: F811
    respuestas = [_crear_tipo(client, n) for n in ("C++", "C#", "C")]
    assert [r.status_code for r in respuestas] == [200, 200, 200], [r.text for r in respuestas]
    assert [r.json()["slug"] for r in respuestas] == ["c", "c-2", "c-3"]


def test_login_tarda_igual_exista_o_no_la_cuenta(client, monkeypatch):  # noqa: F811
    """Se comprueba la contraseña aunque el correo no exista: si no, el tiempo delata qué cuentas hay."""
    comprobadas = []
    real = auth_module.verify_password
    monkeypatch.setattr(auth_module, "verify_password",
                        lambda clave, hash_: comprobadas.append(hash_) or real(clave, hash_))
    r = client.post(f"{A}/auth/login", json={"email": "nadie@empresa.com", "password": "clave-larga-1"})
    assert r.status_code == 401
    assert len(comprobadas) == 1 and comprobadas[0].startswith("$2")


def test_la_migracion_detecta_canales_con_tipo_inexistente(tmp_path, capsys):
    from sqlalchemy import update
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.db.models import TrackedChannel
    from scripts.migrar_sqlite_a_postgres import migrar
    from tests.test_migracion_sqlite_postgres import _origen

    origen = f"sqlite+aiosqlite:///{tmp_path / 'origen.db'}"
    destino = f"sqlite+aiosqlite:///{tmp_path / 'destino.db'}"

    async def preparar():
        await _origen(tmp_path / "origen.db")
        engine = create_async_engine(origen)
        async with engine.begin() as conn:
            await conn.execute(update(TrackedChannel.__table__).where(TrackedChannel.id == 9)
                               .values(channel_type_id=99999))
        await engine.dispose()

    asyncio.run(preparar())
    assert asyncio.run(migrar(origen, destino, aplicar=False)) == 1
    assert "tracked_channels.channel_type_id" in capsys.readouterr().out
