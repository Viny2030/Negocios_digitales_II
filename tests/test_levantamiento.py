"""
Levantamiento diario desde GitHub Actions: las salvaguardas de `scripts/levantar_canales.py`,
el armado del mail de `scripts/notificar_mail.py` y las reglas de los dos workflows.
"""
from datetime import date
from pathlib import Path

import pytest

from app.core.config import Settings
from app.services.worker import DailyJobResult
from scripts import levantar_canales as lc
from scripts import notificar_mail as nm

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def _settings(**overrides) -> Settings:
    base = {"YOUTUBE_API_KEY": "clave", "USE_MOCK_DATA_IF_NO_CREDENTIALS": False}
    return Settings(_env_file=None, **{**base, **overrides})


def test_configuracion_real_no_tiene_problemas():
    assert lc.config_problems(_settings()) == []


def test_sin_clave_o_con_mock_no_corre():
    assert lc.config_problems(_settings(YOUTUBE_API_KEY=None))
    assert lc.config_problems(_settings(USE_MOCK_DATA_IF_NO_CREDENTIALS=True))


async def test_run_se_niega_sin_configuracion_real(monkeypatch):
    monkeypatch.setattr(lc, "get_settings", lambda: _settings(YOUTUBE_API_KEY=None))
    assert await lc.run() == lc.EXIT_UNSAFE_CONFIG


@pytest.mark.parametrize(
    ("hoy", "activos", "esperado"),
    [(802, 802, True), (787, 802, True), (700, 802, False), (0, 802, False), (0, 0, False)],
)
def test_ya_estaba_tomada(hoy, activos, esperado):
    assert lc.already_done(hoy, activos) is esperado


def test_resumen_incluye_conteos_y_recorta_errores():
    result = DailyJobResult(channels_evaluated=3, snapshots_created=2, errors=[f"e{i}" for i in range(60)])
    md = lc.summary_markdown(result, active_channels=3)
    assert "| 3 | 2 | 0 | 60 |" in md
    assert "- e49" in md and "- e50" not in md
    assert "10 más" in md


def test_resumen_ya_estaba():
    md = lc.already_done_markdown(802, 802, date(2026, 11, 28))
    assert "28/11/2026" in md and "802 de 802" in md


@pytest.mark.parametrize(
    ("estado", "modo", "foto", "texto"),
    [
        ("success", "principal", "tomada", "Levantamiento diario: OK"),
        ("success", "respaldo", "tomada", "Levantamiento de respaldo: OK"),
        ("success", "respaldo", "ya_estaba", "ya estaba tomada"),
        ("failure", "principal", "", "FALLÓ"),
        ("cancelled", "principal", "", "CANCELADO"),
    ],
)
def test_asunto_del_mail(estado, modo, foto, texto):
    subject = nm.build_subject(estado, modo, foto)
    assert subject.startswith(nm.PREFIX)
    assert texto in subject


def test_cuerpo_del_mail_con_falla_explica_que_sigue():
    body = nm.build_body("failure", "https://github.com/x/y/actions/runs/1", "")
    assert "respaldo" in body
    assert "falló antes de tomar la foto" in body
    assert "actions/runs/1" in body


def test_mail_sin_configurar_no_falla(monkeypatch):
    for name in ("SMTP_USERNAME", "SMTP_PASSWORD", "MAIL_TO"):
        monkeypatch.delenv(name, raising=False)
    assert nm.main() == 0


def test_los_dos_workflows_existen_y_comparten_la_logica():
    principal = (WORKFLOWS / "levantamiento-canales.yml").read_text(encoding="utf-8")
    respaldo = (WORKFLOWS / "levantamiento-canales-respaldo.yml").read_text(encoding="utf-8")
    assert "workflow_call:" in principal
    assert "uses: ./.github/workflows/levantamiento-canales.yml" in respaldo
    assert "modo: respaldo" in respaldo
    assert 'cron: "17 13 * * *"' in principal
    for cron in ('"47 17 * * *"', '"29 20 * * *"', '"53 22 * * *"'):
        assert f"cron: {cron}" in respaldo
    # Nunca dos corridas a la vez sobre la misma base.
    assert "group: levantamiento-canales" in principal


def test_el_workflow_no_usa_mock_ni_sube_la_base_sin_cifrar():
    principal = (WORKFLOWS / "levantamiento-canales.yml").read_text(encoding="utf-8")
    assert 'USE_MOCK_DATA_IF_NO_CREDENTIALS: "false"' in principal
    assert "--symmetric --cipher-algo AES256" in principal
    assert "path: channel_analytics.db.gpg" in principal
    assert "path: channel_analytics.db\n" not in principal
    # La base solo se reemplaza si cambió de verdad (foto tomada o canales nuevos).
    assert principal.count("steps.foto.outputs.guardar == 'true'") >= 2


# --- Días sin foto -------------------------------------------------------------------------

HOY = date(2026, 12, 11)


def _dias(*nums):
    return {date(2026, 12, n) for n in nums}


def test_detecta_el_dia_sin_foto():
    assert lc.missing_days(_dias(4, 5, 6, 7, 8, 9, 10), date(2026, 11, 27), HOY) == []
    assert lc.missing_days(_dias(4, 5, 6, 7, 8, 9, 10) - {date(2026, 12, 7)}, date(2026, 11, 27), HOY) == [
        date(2026, 12, 7)
    ]


def test_no_cuenta_hoy_ni_dias_anteriores_a_la_primera_foto():
    # Hoy todavía puede faltar (lo toma esta misma corrida); antes de la primera foto no hay hueco.
    assert lc.missing_days(_dias(9, 10), date(2026, 12, 9), HOY) == []
    assert lc.missing_days(set(), None, HOY) == []


def test_la_ventana_es_de_siete_dias():
    assert lc.missing_days(set(), date(2026, 11, 1), HOY) == [date(2026, 12, n) for n in range(4, 11)]


def test_los_dias_sin_foto_van_al_resumen_y_a_la_salida(monkeypatch, tmp_path):
    out = tmp_path / "o"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.delenv("RESUMEN_PATH", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    lc._write_outputs("x", "tomada", [date(2026, 12, 2)])
    assert "dias_sin_foto=2026-12-02" in out.read_text(encoding="utf-8")
    assert "02/12/2026" in lc.missing_days_markdown([date(2026, 12, 2)])
    assert lc.missing_days_markdown([]) == ""


def test_asunto_avisa_dias_sin_foto():
    assert "ATENCIÓN: 2 día(s) sin foto" in nm.build_subject("success", "principal", "tomada", "2026-12-02,2026-12-05")
    assert "ATENCIÓN" not in nm.build_subject("success", "principal", "tomada", "")


def test_el_mail_recibe_los_dias_sin_foto():
    principal = (WORKFLOWS / "levantamiento-canales.yml").read_text(encoding="utf-8")
    assert "DIAS_SIN_FOTO: ${{ steps.foto.outputs.dias_sin_foto }}" in principal
