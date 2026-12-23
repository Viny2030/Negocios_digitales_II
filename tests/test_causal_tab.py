"""Pestaña "Causalidad": ruta de avance, páginas del grafo en los dos idiomas y pestaña del panel."""

import re

import pytest
from fastapi.testclient import TestClient

import app.api.deps as deps
from app.main import app
from scripts import generar_causal as gc
from scripts.generar_diagramas import DOCS_DIR


def test_avance_sin_efectos_y_con_sesion(monkeypatch):
    with TestClient(app) as client:
        data = client.get("/api/v1/causal/status").json()
        assert data["min_weeks"] == 12
        assert data["usable_weeks"] + data["missing_weeks"] >= 12
        assert set(data) == {
            "min_weeks", "usable_weeks", "missing_weeks", "expected_date", "channels", "weeks", "stale_days", "excluded",
        }
        monkeypatch.setattr(deps.settings, "REQUIRE_LOGIN", True)
        assert client.get("/api/v1/causal/status").status_code == 401


@pytest.mark.parametrize(("path", "lang"), [("/guia/causal", "es"), ("/guia/en/causal", "en")])
def test_las_paginas_se_sirven(path, lang):
    r = TestClient(app).get(path)
    assert r.status_code == 200
    assert f'<html lang="{lang}">' in r.text
    assert r.text.count('<pre class="mermaid">') == 2


@pytest.mark.parametrize("path", list(gc.outputs()))
def test_los_archivos_coinciden_con_el_generador(path):
    assert path.read_text(encoding="utf-8") == gc.outputs()[path], "correr `python -m scripts.generar_causal`"


def test_los_dos_idiomas_dicen_lo_mismo():
    es, en = gc.PAGES["es"], gc.PAGES["en"]
    assert es.keys() == en.keys()
    for key in ("question_items", "adjust_rows", "assume_items"):
        assert len(es[key]) == len(en[key])
    # mismos nodos y flechas: se comparan sin los textos ni los nombres de clase
    shape = lambda s: re.sub(r'"[^"]*"', "", s).replace("effect", "efecto").replace("hidden", "oculto")  # noqa: E731
    assert [shape(g) for g in es["graphs"]] == [shape(g) for g in en["graphs"]]


def test_los_grafos_son_los_del_diseno():
    design = (DOCS_DIR / "diseno_inferencia_causal.md").read_text(encoding="utf-8")
    assert all(g in design for g in gc.PAGES["es"]["graphs"])


def test_la_pestana_tiene_los_mismos_textos_en_los_dos_idiomas():
    html = TestClient(app).get("/dashboard").text
    assert 'data-tab="causalidad"' in html and 'id="tab-causalidad"' in html
    block = html[html.index("const CAUSAL_TEXT"):html.index("const causalState")]
    es, en = block.split("    en: {")
    keys = re.compile(r"(?:^|[{,])\s*(\w+): [\"{]", re.M)
    assert keys.findall(es.split("es: {")[1]) == keys.findall(en)
