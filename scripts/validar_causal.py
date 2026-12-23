"""
Prueba el estimador causal con paneles inventados, donde el efecto verdadero se conoce.

    python -m scripts.validar_causal            # tabla del punto 5 del diseño

No usa datos de YouTube ni la base.
"""

import argparse
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from app.services.causal_panel import posts_on_views, views_on_posts

RHO, PHI, FEEDBACK, CATEGORIES, BURN = 0.4, 0.2, 0.10, 12, 30


def simulate(rng, channels, weeks, effect=0.1, feedback=FEEDBACK, hidden=0.0):
    """Panel con canales distintos, semanas de categoría, realimentación y, si `hidden` > 0, un hecho oculto."""
    total = weeks + BURN
    category = np.arange(channels) % CATEGORIES
    own = rng.normal(size=channels)
    shock = rng.normal(0, 0.15, (CATEGORIES, total))[category]
    event = hidden * rng.normal(size=(channels, total))
    noise_a, noise_g = rng.normal(0, 0.45, (channels, total)), 0.7 * rng.standard_t(4, (channels, total)) / 2**0.5
    posts, views = np.zeros((channels, total)), np.zeros((channels, total))
    for t in range(1, total):
        posts[:, t] = (
            1 + 0.8 * own + PHI * posts[:, t - 1] + feedback * views[:, t - 1] + 0.5 * shock[:, t]
            + noise_a[:, t] + 0.45 * event[:, t]
        )
        views[:, t] = (
            0.4 + 0.45 * own + RHO * views[:, t - 1] + effect * (posts[:, t] + posts[:, t - 1]) + shock[:, t]
            + noise_g[:, t] + 0.7 * event[:, t]
        )
    return posts[:, BURN:], views[:, BURN:], category


def true_effect(effect, feedback=FEEDBACK):
    """Efecto total sobre la semana siguiente: directo, por las vistas de esta y por lo que se publica después."""
    return effect + RHO * effect + effect * (PHI + feedback * effect)


def _one(job):
    seed, question, channels, weeks, effect, feedback, hidden = job
    panel = simulate(np.random.default_rng(seed), channels, weeks, effect, feedback, hidden)
    e = (posts_on_views if question == "P1" else views_on_posts)(*panel)
    return e.effect, e.std_error


CASES = [
    ("P1", 800, 12, 0.1, 0.1, 0), ("P1", 800, 26, 0.1, 0.1, 0), ("P1", 2000, 12, 0.1, 0.1, 0), ("P1", 2000, 26, 0.1, 0.1, 0),
    ("P1", 2000, 12, 0, 0.1, 0), ("P1", 2000, 26, 0, 0.1, 0), ("P1", 2000, 26, 0, 0.1, 0.2), ("P1", 2000, 26, 0, 0.1, 0.5),
    ("P2", 2000, 12, 0.1, 0.1, 0), ("P2", 2000, 12, 0.1, 0, 0),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paneles", type=int, default=200)
    parser.add_argument("--procesos", type=int, default=6)
    args = parser.parse_args()
    print("pregunta canales semanas oculto | real  media  desvío | margen contiene la verdad | menor efecto detectable")
    with ProcessPoolExecutor(args.procesos) as pool:
        for case in CASES:
            q, n, t, effect, feedback, hidden = case
            truth = true_effect(effect, feedback) if q == "P1" else feedback
            b, se = np.array(list(pool.map(_one, [(s, *case) for s in range(args.paneles)], chunksize=5))).T
            cover = np.mean(np.abs(b - truth) < 1.96 * se)
            print(f"{q} {n:5d} {t:3d} {hidden:4.1f} | {truth:.3f} {b.mean():+.3f} {b.std():.3f} | {cover:4.0%} | {2.8 * b.std():.3f}", flush=True)


if __name__ == "__main__":
    main()
