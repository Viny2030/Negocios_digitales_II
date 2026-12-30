"""
Panel canal por semana a partir de las fotos diarias (diseño: docs/diseno_inferencia_causal.md).

Cada semana va de lunes a domingo y se mide entre la foto del domingo anterior y la de ese domingo. Si falta
una, se usa la del día de al lado y el cambio se lleva a siete días.
"""

import asyncio
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChannelMetricSnapshot, TrackedChannel
from app.services.causal_panel import MIN_WEEKS, count_weeks

# Primera semana con fotos en los dos domingos. Queda después del cambio de noviembre de 2026 en la forma de
# contar vistas: lo anterior no es comparable.
PANEL_START = date(2026, 11, 30)
MIN_VIEWS = 1_000
STALE_SHARE = 0.5
CLIP_PERCENTILES = (1, 99)
_COLUMNS = ["channel", "category", "day", "posts", "views"]


@dataclass(frozen=True)
class WeeklyPanel:
    posts: np.ndarray  # log(1 + publicaciones de la semana); NaN = sin dato
    views: np.ndarray  # crecimiento de vistas, en puntos porcentuales logarítmicos
    groups: np.ndarray  # categoría, separando a los canales que entraron con el panel ya empezado
    channels: list[int]
    weeks: list[date]  # lunes de cada semana
    stale_days: list[date]  # días que repiten las vistas del anterior: YouTube no actualizó o la foto es copia
    excluded: dict[str, int]  # semanas-canal descartadas, por motivo

    @property
    def usable_weeks(self) -> int:
        """Semanas con datos de suficientes canales."""
        return count_weeks(self.posts, self.views)

    @property
    def channels_by_week(self) -> list[int]:
        return [int(n) for n in (np.isfinite(self.posts) & np.isfinite(self.views)).sum(axis=0)]

    @property
    def expected_date(self) -> date | None:
        """Domingo en que se llegaría al mínimo si no se pierde ninguna semana. None si ya se llegó."""
        if not self.missing_weeks:
            return None
        closed = self.weeks[-1] + timedelta(days=6) if self.weeks else PANEL_START - timedelta(days=1)
        return closed + timedelta(weeks=self.missing_weeks)

    @property
    def missing_weeks(self) -> int:
        """Cuántas faltan para poder informar un efecto."""
        return max(MIN_WEEKS - self.usable_weeks, 0)


async def load_weekly_panel(session: AsyncSession, platform: str = "youtube") -> WeeklyPanel:
    """Incluye canales dados de baja: sacarlos dejaría solo a los que sobrevivieron."""
    snap = ChannelMetricSnapshot
    rows = await session.execute(
        select(snap.tracked_channel_id, TrackedChannel.channel_type_id, snap.snapshot_date, snap.total_posts, snap.total_views)
        .join(TrackedChannel, TrackedChannel.id == snap.tracked_channel_id)
        .where(TrackedChannel.platform == platform, snap.snapshot_date >= PANEL_START - timedelta(days=2))
    )
    return await asyncio.to_thread(build_weekly_panel, pd.DataFrame(rows.all(), columns=_COLUMNS))


def build_weekly_panel(photos: pd.DataFrame, start: date = PANEL_START) -> WeeklyPanel:
    """`photos`: una fila por canal y día, con las columnas channel, category, day, posts y views."""
    if start.weekday() != 0:
        raise ValueError("El panel tiene que empezar un lunes")
    photos = photos.assign(day=pd.to_datetime(photos["day"]))
    posts = photos.pivot(index="channel", columns="day", values="posts").astype(float)
    views = photos.pivot(index="channel", columns="day", values="views").astype(float)
    stale = _stale_days(views)
    posts, views = posts.drop(columns=stale), views.drop(columns=stale)

    # Domingos que cierran cada semana. El primero es la víspera del comienzo.
    first = pd.Timestamp(start) - pd.Timedelta(days=1)
    last = photos["day"].max() if len(photos) else first
    sundays = list(pd.date_range(first, last, freq="7D")) if last >= first else [first]
    n, weeks = len(posts), len(sundays) - 1
    p, v, day = (np.full((n, weeks + 1), np.nan) for _ in range(3))
    for k, sunday in enumerate(sundays):
        for shift in (0, -1, 1):
            photo = sunday + pd.Timedelta(days=shift)
            if photo not in views.columns:
                continue
            fill = np.isnan(v[:, k]) & views[photo].notna().to_numpy() & posts[photo].notna().to_numpy()
            p[fill, k], v[fill, k], day[fill, k] = posts[photo][fill], views[photo][fill], 7 * k + shift

    span = np.diff(day, axis=1)
    new_posts, new_views = np.diff(p, axis=1), np.diff(v, axis=1)
    complete = np.isfinite(span)
    small = complete & (v[:, :-1] < MIN_VIEWS)
    fewer_posts = complete & ~small & (new_posts < 0)
    fewer_views = complete & ~small & ~fewer_posts & (new_views < 0)
    keep = complete & ~small & ~fewer_posts & ~fewer_views

    a, g = np.full((n, weeks), np.nan), np.full((n, weeks), np.nan)
    a[keep] = np.log1p(new_posts[keep] * 7 / span[keep])
    g[keep] = 100 * np.log(v[:, 1:][keep] / v[:, :-1][keep]) * 7 / span[keep]
    if keep.any():
        g = np.clip(g, *np.percentile(g[keep], CLIP_PERCENTILES))

    category = photos.groupby("channel")["category"].first().reindex(posts.index).fillna(-1).to_numpy(int)
    late = np.isnan(v[:, 0])
    return WeeklyPanel(
        posts=a, views=g, groups=2 * category + late, channels=[int(c) for c in posts.index],
        weeks=[(s + pd.Timedelta(days=1)).date() for s in sundays[:-1]], stale_days=[d.date() for d in stale],
        excluded={
            "missing_photo": int((~complete).sum()), "small_channel": int(small.sum()),
            "fewer_videos": int(fewer_posts.sum()), "fewer_views": int(fewer_views.sum()),
        },
    )


def _stale_days(views: pd.DataFrame) -> list[pd.Timestamp]:
    """Días en que la mayoría de los canales repite exactamente las vistas de su foto anterior."""
    change = views - views.ffill(axis=1).shift(axis=1)
    known = change.notna().sum()
    share = (change == 0).sum() / known.where(known >= 20)
    return list(share.index[share > STALE_SHARE])
