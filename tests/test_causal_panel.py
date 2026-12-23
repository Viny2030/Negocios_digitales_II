"""El estimador tiene que recuperar un efecto conocido, no inventar uno nulo y no informar sin datos suficientes."""

import numpy as np
import pytest

from app.services.causal_panel import InsufficientPanelError, posts_on_views, views_on_posts
from scripts.validar_causal import simulate, true_effect


def _panels(n=8, channels=1000, weeks=12, **kwargs):
    return [simulate(np.random.default_rng(seed), channels, weeks, **kwargs) for seed in range(n)]


def _mean(results):
    """Promedio de los efectos y su error."""
    return np.mean([r.effect for r in results]), np.mean([r.std_error for r in results]) / len(results) ** 0.5


@pytest.mark.parametrize("effect", [0.1, 0.0])
def test_recupera_el_efecto_verdadero_y_la_correlacion_no(effect):
    panels = _panels(effect=effect)
    truth = true_effect(effect)
    estimate, error = _mean([posts_on_views(*p) for p in panels])
    assert abs(estimate - truth) < 3 * error
    assert error < 0.025
    posts, views, _ = panels[0]
    naive = np.polyfit(posts[:, 1:-1].ravel(), views[:, 2:].ravel(), 1)[0]
    assert naive > truth + 0.4


@pytest.mark.parametrize("feedback", [0.1, 0.0])
def test_pregunta_inversa(feedback):
    """Con publicaciones que sí influyen en las vistas, no confunde esa flecha con la contraria."""
    estimate, error = _mean([views_on_posts(*p) for p in _panels(effect=0.1, feedback=feedback)])
    assert abs(estimate - feedback) < 3 * error


def test_acierta_con_semanas_faltantes():
    results = []
    for seed, (posts, views, category) in enumerate(_panels(effect=0.1, weeks=16)):
        missing = np.random.default_rng(100 + seed).random(posts.shape) < 0.05
        results.append(posts_on_views(np.where(missing, np.nan, posts), views, category))
    estimate, error = _mean(results)
    assert abs(estimate - true_effect(0.1)) < 3 * error


def test_un_hecho_oculto_inventa_un_efecto():
    """Límite conocido del método: si este test falla, hay que revisar lo que dice el diseño."""
    estimate, error = _mean([posts_on_views(*p) for p in _panels(effect=0.0, hidden=0.5)])
    assert estimate > 4 * error


def test_no_depende_del_orden_ni_de_la_escala_del_canal():
    posts, views, category = _panels(1)[0]
    base = posts_on_views(posts, views, category)
    order = np.random.default_rng(1).permutation(len(category))
    shuffled = posts_on_views(posts[order], views[order], category[order])
    own = np.random.default_rng(2).normal(0, 5, (len(category), 1))
    shifted = posts_on_views(posts + own, views - 2 * own, category)
    for other in (shuffled, shifted):
        assert (other.effect, other.std_error) == pytest.approx((base.effect, base.std_error))
    low, high = base.interval
    assert low < base.effect < high


def test_no_informa_sin_datos_suficientes():
    posts, views, category = _panels(1)[0]
    with pytest.raises(InsufficientPanelError, match="11 semanas"):
        posts_on_views(posts[:, :11], views[:, :11], category)
    with pytest.raises(InsufficientPanelError, match="canales"):
        views_on_posts(posts[:50], views[:50], category[:50])
    with pytest.raises(InsufficientPanelError, match="Hay 0 semanas"):
        posts_on_views(np.full_like(posts, np.nan), views, category)
    gap = np.where(np.arange(12) == 5, np.nan, posts)  # doce columnas, pero una semana sin fotos
    with pytest.raises(InsufficientPanelError, match="11 semanas"):
        posts_on_views(gap, views, category)
    with pytest.raises(ValueError, match="matrices"):
        posts_on_views(posts, views[:, 1:], category)
