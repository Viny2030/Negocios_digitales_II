"""De las fotos diarias al panel semanal: tiene que devolver lo publicado y crecido, y descartar lo que no sirve."""

from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from app.services.causal_panel import posts_on_views
from app.services.weekly_panel import PANEL_START, build_weekly_panel, load_weekly_panel
from scripts.estado_panel_causal import describe
from scripts.validar_causal import simulate

SUNDAY = PANEL_START - timedelta(days=1)


def _photos(weekly_posts, growth, category=None, first_day=SUNDAY):
    """Fotos diarias de canales que publican y crecen parejo dentro de cada semana."""
    n, weeks = weekly_posts.shape
    step = np.repeat(np.arange(weeks), 7)
    posts = 500 + np.c_[np.zeros(n), np.cumsum(weekly_posts[:, step] / 7, axis=1)]
    views = 1e7 * np.exp(np.c_[np.zeros(n), np.cumsum(growth[:, step] / 700, axis=1)])
    days = np.tile([first_day + timedelta(days=i) for i in range(7 * weeks + 1)], n)
    channel = np.repeat(np.arange(n), 7 * weeks + 1)
    category = np.zeros(n, int) if category is None else category
    return pd.DataFrame({
        "channel": channel, "category": category[channel], "day": days, "posts": posts.ravel(), "views": views.ravel(),
    })


def _steady(n=30, weeks=3):
    return _photos(np.full((n, weeks), 7.0), np.full((n, weeks), 1.0))


def test_mide_publicaciones_y_crecimiento_por_semana():
    weekly = np.tile([[7.0, 0.0, 14.0]], (30, 1))
    growth = np.tile([[1.0, 2.0, 0.5]], (30, 1))
    panel = build_weekly_panel(_photos(weekly, growth))
    np.testing.assert_allclose(panel.posts, np.log1p(weekly), atol=1e-6)
    np.testing.assert_allclose(panel.views, growth, atol=1e-6)
    assert panel.weeks == [PANEL_START + timedelta(days=7 * k) for k in range(3)]
    assert sum(panel.excluded.values()) == 0


def test_domingo_sin_foto_usa_el_dia_de_al_lado_y_lleva_a_siete_dias():
    photos = _steady()
    panel = build_weekly_panel(photos[photos["day"] != SUNDAY + timedelta(days=7)])
    np.testing.assert_allclose(panel.posts, np.log(8), atol=1e-6)
    np.testing.assert_allclose(panel.views, 1.0, atol=1e-6)


def test_hueco_largo_deja_las_dos_semanas_sin_dato():
    photos = _steady()
    gap = [SUNDAY + timedelta(days=d) for d in (6, 7, 8)]
    panel = build_weekly_panel(photos[~photos["day"].isin(gap)])
    assert np.isnan(panel.views[:, :2]).all() and np.isfinite(panel.views[:, 2]).all()
    assert panel.excluded["missing_photo"] == 60


def test_domingo_en_que_youtube_no_actualizo():
    photos = _steady()
    sunday, saturday = SUNDAY + timedelta(days=7), SUNDAY + timedelta(days=6)
    for column in ("views", "posts"):
        photos.loc[photos["day"] == sunday, column] = photos.loc[photos["day"] == saturday, column].to_numpy()
    panel = build_weekly_panel(photos)
    assert panel.stale_days == [sunday]
    np.testing.assert_allclose(panel.views, 1.0, atol=1e-6)


def test_descarta_bajas_y_canales_chicos():
    photos = _steady()
    after = photos["day"] >= SUNDAY + timedelta(days=9)
    photos.loc[after & (photos["channel"] == 0), "posts"] -= 100
    photos.loc[after & (photos["channel"] == 1), "views"] *= 0.5
    photos.loc[photos["channel"] == 2, "views"] /= 1e5
    panel = build_weekly_panel(photos)
    assert np.isnan(panel.posts[[0, 1], 1]).all() and np.isfinite(panel.posts[[0, 1]][:, [0, 2]]).all()
    assert np.isnan(panel.views[2]).all()
    assert panel.excluded == {
        "missing_photo": 0, "small_channel": 3, "fewer_videos": 1, "fewer_views": 1,
    }


def test_separa_a_los_canales_que_entraron_despues():
    photos = _steady()
    late = (photos["channel"] >= 20) & (photos["day"] < SUNDAY + timedelta(days=7))
    panel = build_weekly_panel(photos[~late])
    assert len(set(panel.groups[:20])) == 1 and len(set(panel.groups)) == 2
    assert np.isnan(panel.views[20:, 0]).all() and np.isfinite(panel.views[20:, 1:]).all()


def test_no_usa_fotos_anteriores_al_cambio_de_conteo_ni_semanas_sin_cerrar():
    panel = build_weekly_panel(_photos(np.full((30, 5), 7.0), np.ones((30, 5)), first_day=SUNDAY - timedelta(days=10)))
    assert panel.weeks[0] == PANEL_START
    assert len(panel.weeks) == 3  # 25 días desde el comienzo: tres semanas cerradas
    assert panel.missing_weeks == 12  # con 30 canales ninguna semana alcanza
    assert panel.expected_date == PANEL_START + timedelta(weeks=15, days=-1)
    empty = build_weekly_panel(_steady().iloc[:0])
    assert empty.weeks == [] and empty.usable_weeks == 0


def test_de_punta_a_punta_da_el_mismo_efecto_que_con_los_datos_exactos():
    posts, views, category = simulate(np.random.default_rng(3), 600, 14)
    posts, views = np.clip(posts, 0, None), np.clip(views, 0, None)
    panel = build_weekly_panel(_photos(np.expm1(posts), views, category))
    exact = posts_on_views(posts, np.clip(views, *np.percentile(views, (1, 99))), category)
    result = posts_on_views(panel.posts, panel.views, panel.groups)
    assert result.effect == pytest.approx(exact.effect, abs=1e-6)
    assert result.weeks == panel.usable_weeks == 14 and panel.missing_weeks == 0


async def test_lee_la_base():
    from app.db.models import ChannelMetricSnapshot, TrackedChannel
    from app.db.session import get_session_ctx, init_db

    await init_db()
    async with get_session_ctx() as session:
        channel = TrackedChannel(platform="youtube", native_id="panel-semanal", active=False)
        other = TrackedChannel(platform="tiktok", native_id="panel-semanal")
        session.add_all([channel, other])
        await session.flush()
        for owner in (channel, other):
            for days, posts, views in ((0, 10, 100_000), (7, 17, 101_000)):
                session.add(ChannelMetricSnapshot(
                    tracked_channel_id=owner.id, snapshot_date=SUNDAY + timedelta(days=days), total_posts=posts,
                    total_views=views, fetched_at=datetime(2026, 12, 6),
                ))
        await session.flush()
        panel = await load_weekly_panel(session)
        await session.rollback()
    assert other.id not in panel.channels
    row = panel.channels.index(channel.id)
    assert panel.weeks[0] == PANEL_START
    assert panel.posts[row, 0] == pytest.approx(np.log(8))


def test_resumen_del_estado_no_muestra_efectos():
    text = describe(build_weekly_panel(_steady()))
    assert "semanas cerradas: 3" in text and "Faltan 12 semanas" in text
    assert "efecto" not in text.lower()
