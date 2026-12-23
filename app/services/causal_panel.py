"""
Efectos causales en un panel canal por semana (diseño: docs/diseno_inferencia_causal.md).

P1: publicaciones de esta semana → crecimiento de vistas de la siguiente.
P2: crecimiento de vistas de esta semana → publicaciones de la siguiente.

Lo propio de cada canal se elimina restando a cada semana el promedio de sus semanas *posteriores*
(desvíos ortogonales hacia adelante), y cada variable se instrumenta con su distancia al promedio de las
semanas *anteriores*. A diferencia del efecto fijo común, así no hay sesgo por tener pocas semanas. Lo que le
pasa a una categoría en una semana se elimina con un efecto por categoría y semana.

El resultado vale solo bajo los supuestos del diseño; el principal es que no haya un hecho propio de la semana,
no observado, que mueva a la vez publicaciones y vistas.
"""

from dataclasses import dataclass

import numpy as np

MIN_WEEKS = 12
MIN_CHANNELS = 100


class InsufficientPanelError(ValueError):
    """El panel no alcanza para informar un efecto."""


@dataclass(frozen=True)
class CausalEstimate:
    effect: float
    std_error: float
    channels: int
    weeks: int
    observations: int

    @property
    def interval(self) -> tuple[float, float]:
        """Margen del 95 %."""
        return self.effect - 1.96 * self.std_error, self.effect + 1.96 * self.std_error


def posts_on_views(posts: np.ndarray, views: np.ndarray, category: np.ndarray) -> CausalEstimate:
    """P1. Matrices canal × semana (`NaN` = sin dato): log(1 + publicaciones) y crecimiento de vistas."""
    posts, views, category = _check(posts, views, category)
    # Vistas de t+1 según publicaciones de t, dadas las vistas y publicaciones de t-1. Las vistas de t no
    # se controlan: son parte del camino del efecto.
    return _estimate(views[:, 2:], [posts[:, 1:-1], views[:, :-2], posts[:, :-2]], category, count_weeks(posts, views))


def views_on_posts(posts: np.ndarray, views: np.ndarray, category: np.ndarray) -> CausalEstimate:
    """P2. Acá sí se controlan las publicaciones de t: influyen en las vistas de t y en lo que se publica después."""
    posts, views, category = _check(posts, views, category)
    return _estimate(
        posts[:, 2:], [views[:, 1:-1], posts[:, 1:-1], views[:, :-2], posts[:, :-2]], category, count_weeks(posts, views),
    )


def _check(posts, views, category):
    posts, views, category = np.asarray(posts, float), np.asarray(views, float), np.asarray(category)
    if posts.ndim != 2 or posts.shape != views.shape or category.shape != posts.shape[:1]:
        raise ValueError("posts y views tienen que ser matrices canal × semana iguales, con una categoría por canal")
    if len(posts) < MIN_CHANNELS:
        raise InsufficientPanelError(f"Hay {len(posts)} canales y hacen falta {MIN_CHANNELS}")
    if count_weeks(posts, views) < MIN_WEEKS:
        raise InsufficientPanelError(f"Hay {count_weeks(posts, views)} semanas con datos y hacen falta {MIN_WEEKS}")
    return posts, views, category


def count_weeks(posts: np.ndarray, views: np.ndarray) -> int:
    """Semanas con datos de suficientes canales: una semana sin fotos ocupa su lugar, pero no cuenta."""
    return int(((np.isfinite(posts) & np.isfinite(views)).sum(axis=0) >= MIN_CHANNELS).sum())


def _estimate(y: np.ndarray, regressors: list[np.ndarray], category: np.ndarray, weeks: int) -> CausalEstimate:
    x = np.stack(regressors, axis=2)
    valid = np.isfinite(y) & np.isfinite(x).all(axis=2)
    n, periods = y.shape
    data = np.where(valid[..., None], np.concatenate([y[..., None], x], axis=2), 0.0)
    later, scale = _minus_other_weeks(data, valid, forward=True)
    instruments, before = _minus_other_weeks(data[..., 1:], valid, forward=False)
    use = valid & (scale > 0) & (before > 0)
    channel = np.nonzero(use)[0]
    channels = len(np.unique(channel))
    if channels < MIN_CHANNELS:
        raise InsufficientPanelError(f"Hay {channels} canales con datos suficientes y hacen falta {MIN_CHANNELS}")

    both = np.concatenate([later, instruments], axis=2)
    groups = [np.flatnonzero(category == c) for c in np.unique(category[channel])]
    both = np.concatenate([_without_category_weeks(both[g], valid[g], use[g]) for g in groups])
    channel = np.concatenate([g[np.nonzero(use[g])[0]] for g in groups])
    k = x.shape[2]
    y_, x_, z = both[:, 0], both[:, 1:k + 1], both[:, k + 1:]

    bread = np.linalg.inv(z.T @ x_)
    beta = bread @ (z.T @ y_)
    # Margen de error agrupado por canal: las semanas de un mismo canal no son independientes.
    scores = np.zeros((n, k))
    np.add.at(scores, channel, z * (y_ - x_ @ beta)[:, None])
    cov = bread @ (scores.T @ scores) @ bread.T * channels / (channels - 1)
    return CausalEstimate(float(beta[0]), float(np.sqrt(cov[0, 0])), channels, weeks, len(y_))


def _without_category_weeks(data: np.ndarray, valid: np.ndarray, use: np.ndarray) -> np.ndarray:
    """Descuenta, en una categoría, lo que le pasó cada semana. Devuelve solo las filas de `use`."""
    n, periods = valid.shape
    # Una columna por semana, pasada por la misma transformación que los datos.
    weeks = np.broadcast_to(np.eye(periods), (n, periods, periods)) * valid[..., None]
    d = _minus_other_weeks(weeks, valid, forward=True)[0][use]
    rows = data[use]
    return rows - d @ (np.linalg.pinv(d.T @ d, hermitian=True) @ (d.T @ rows))


def _minus_other_weeks(a: np.ndarray, valid: np.ndarray, *, forward: bool) -> tuple[np.ndarray, np.ndarray]:
    """Cada semana menos el promedio de las posteriores (o anteriores) con dato, y cuántas había."""
    if forward:
        out, count = _minus_other_weeks(a[:, ::-1], valid[:, ::-1], forward=False)
        out, count = out[:, ::-1], count[:, ::-1]
        # Reescala para que todas las semanas tengan la misma varianza.
        return out * np.sqrt(count / (count + 1))[..., None], count
    count = np.cumsum(valid, axis=1) - valid
    a = np.where(valid[..., None], a, 0.0)
    return a - (np.cumsum(a, axis=1) - a) / np.maximum(count, 1)[..., None], count
