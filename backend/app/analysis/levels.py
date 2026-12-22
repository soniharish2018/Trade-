"""Support, resistance, supply and demand.

Candidates come from several independent places (swings on three timeframes, previous day / week / 30-day extremes,
the opening range, pivots, round numbers, option writers' strikes). Nearby candidates merge into a zone, and the zone
is then graded by how price and volume behaved there.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import numpy as np

from . import indicators as I
from .bars import Bars, resample

ROUND_STEP = {"NIFTY": 500.0, "BANKNIFTY": 1000.0, "SENSEX": 1000.0}


@dataclass(slots=True)
class Level:
    price: float
    low: float
    high: float
    side: str  # SUPPORT / RESISTANCE relative to the current price
    strength: float  # 0..100
    touches: int
    holds: int
    volume_confirmed: bool | None  # None when there is no volume to judge by
    status: str  # INTACT / TESTING / REJECTED / BROKEN / RETEST
    sources: list[str]
    last_touch: datetime | None = None


@dataclass(slots=True)
class Zone:
    kind: str  # DEMAND / SUPPLY
    low: float
    high: float
    formed: datetime
    fresh: bool
    volume_confirmed: bool | None


@dataclass(slots=True)
class LevelMap:
    spot: float
    atr15: float
    levels: list[Level]
    demand: list[Zone] = field(default_factory=list)
    supply: list[Zone] = field(default_factory=list)
    refs: dict[str, float] = field(default_factory=dict)

    def _side(self, side: str) -> list[Level]:
        return sorted((x for x in self.levels if x.side == side), key=lambda x: abs(x.price - self.spot))

    @property
    def supports(self) -> list[Level]:
        return self._side("SUPPORT")

    @property
    def resistances(self) -> list[Level]:
        return self._side("RESISTANCE")

    def immediate(self, side: str, min_strength: float = 35.0) -> Level | None:
        xs = self._side(side)
        return next((x for x in xs if x.strength >= min_strength), xs[0] if xs else None)

    def major(self, side: str) -> Level | None:
        """Strongest level within 3%, beyond the immediate one when there is a choice."""
        near = self.immediate(side)
        xs = [x for x in self._side(side) if abs(x.price / self.spot - 1) <= 0.03]
        beyond = [x for x in xs if near is None or abs(x.price - self.spot) > abs(near.price - self.spot)]
        pool = beyond or xs
        return max(pool, key=lambda x: x.strength) if pool else None


@dataclass(slots=True)
class _Cand:
    price: float
    weight: float
    source: str


def _candidates(index: str, daily: Bars, m15: Bars, spot: float, walls: tuple[float | None, float | None]) -> tuple[list[_Cand], dict[str, float]]:
    """`daily` holds finished sessions only; `m15` may include today's finished bars."""
    out: list[_Cand] = []
    refs: dict[str, float] = {}
    d30 = daily.tail(30)
    sh, sl = I.swings(d30.h, d30.l, 2, 2)
    out += [_Cand(float(d30.h[i]), 2.0, "daily swing high") for i in sh]
    out += [_Cand(float(d30.l[i]), 2.0, "daily swing low") for i in sl]
    h1 = resample(m15, 60)
    sh, sl = I.swings(h1.h, h1.l, 3, 3)
    out += [_Cand(float(h1.h[i]), 1.5, "1h swing high") for i in sh]
    out += [_Cand(float(h1.l[i]), 1.5, "1h swing low") for i in sl]
    sh, sl = I.swings(m15.h, m15.l, 4, 4)
    n = len(m15)
    out += [_Cand(float(m15.h[i]), 1.0 if n - i < 250 else 0.6, "15m swing high") for i in sh]
    out += [_Cand(float(m15.l[i]), 1.0 if n - i < 250 else 0.6, "15m swing low") for i in sl]

    if len(daily):
        pdh, pdl, pdc = float(daily.h[-1]), float(daily.l[-1]), float(daily.c[-1])
        refs |= {"previous_day_high": pdh, "previous_day_low": pdl, "previous_close": pdc}
        out += [_Cand(pdh, 1.8, "previous day high"), _Cand(pdl, 1.8, "previous day low"), _Cand(pdc, 0.8, "previous close")]
        for name, px in I.pivots(pdh, pdl, pdc).items():
            refs[f"pivot_{name}"] = px
            if name in ("P", "R1", "S1"):
                out.append(_Cand(px, 0.8, f"pivot {name}"))
            elif name in ("R2", "S2"):
                out.append(_Cand(px, 0.5, f"pivot {name}"))
        week = (daily.day + 3) // 7  # Monday-based week number
        this_week = (int(m15.day[-1]) + 3) // 7 if len(m15) else int(week[-1]) + 1
        prev = week == max((int(w) for w in np.unique(week) if w < this_week), default=-1)
        if prev.any():
            pwh, pwl = float(daily.h[prev].max()), float(daily.l[prev].min())
            refs |= {"previous_week_high": pwh, "previous_week_low": pwl}
            out += [_Cand(pwh, 2.0, "previous week high"), _Cand(pwl, 2.0, "previous week low")]
        hi30, lo30 = float(d30.h.max()), float(d30.l.min())
        refs |= {"high_30d": hi30, "low_30d": lo30}
        out += [_Cand(hi30, 2.5, "30-day high"), _Cand(lo30, 2.5, "30-day low")]

    if n and len(daily) and m15.day[-1] > daily.day[-1]:  # a session is running
        today = m15.day == m15.day[-1]
        first = today & (m15.slot < 2)
        if first.sum() == 2:
            orh, orl = float(m15.h[first].max()), float(m15.l[first].min())
            refs |= {"opening_range_high": orh, "opening_range_low": orl}
            out += [_Cand(orh, 1.0, "opening range high"), _Cand(orl, 1.0, "opening range low")]
    step = ROUND_STEP.get(index, 500.0)
    base = math.floor(spot / step) * step
    out += [_Cand(base + k * step, 0.6, "round number") for k in (-1, 0, 1, 2)]
    call_wall, put_wall = walls
    if call_wall:
        out.append(_Cand(call_wall, 1.6, "call writers"))
    if put_wall:
        out.append(_Cand(put_wall, 1.6, "put writers"))
    lo, hi = spot * 0.94, spot * 1.06
    return [c for c in out if lo <= c.price <= hi], refs


def build_levels(
    index: str,
    daily: Bars,
    m15: Bars,
    spot: float,
    walls: tuple[float | None, float | None] = (None, None),
    rvol15: I.F | None = None,
) -> LevelMap | None:
    """`m15` must contain finished bars only."""
    if len(m15) < 40 or len(daily) < 5:
        return None
    m15 = m15.tail(26 * 30)
    rv = rvol15[-len(m15) :] if rvol15 is not None else I.relative_volume(m15.v, m15.slot)
    atr = float(I.atr(m15.h, m15.l, m15.c)[-1])
    cands, refs = _candidates(index, daily, m15, spot, walls)
    if not cands:
        return None
    cands.sort(key=lambda c: c.price)
    tol = max(0.0006 * spot, 0.3 * atr)
    clusters: list[list[_Cand]] = []
    for c in cands:
        if clusters:
            g = clusters[-1]
            mean = sum(x.price * x.weight for x in g) / sum(x.weight for x in g)
            if c.price - mean <= tol and c.price - g[0].price <= 2.5 * tol:
                g.append(c)
                continue
        clusters.append([c])

    levels = [_grade(g, m15, rv, atr, spot) for g in clusters]
    levels = [x for x in levels if x.strength >= 18]
    demand, supply = _zones(m15, rv, atr, spot)
    return LevelMap(spot, atr, levels, demand, supply, refs)


def _grade(g: list[_Cand], b: Bars, rv: I.F, atr: float, spot: float) -> Level:
    wsum = sum(x.weight for x in g)
    px = sum(x.price * x.weight for x in g) / wsum
    lo, hi = min(x.price for x in g), max(x.price for x in g)
    pad = 0.12 * atr
    zlo, zhi = min(lo, px - pad), max(hi, px + pad)
    inside = (b.l <= zhi) & (b.h >= zlo)
    # A touch is an arrival: the bar meets the zone after four bars away from it.
    idx = np.flatnonzero(inside)
    starts = [int(i) for k, i in enumerate(idx) if k == 0 or i - idx[k - 1] > 4]
    holds = 0
    for i in starts:
        before = b.c[i - 1] if i else b.o[i]
        after = b.c[i + 1 : i + 5]
        if len(after) == 0:
            continue
        if before > zhi and after.max() >= zhi + 0.6 * atr and after.min() > zlo - 0.3 * atr:
            holds += 1
        elif before < zlo and after.min() <= zlo - 0.6 * atr and after.max() < zhi + 0.3 * atr:
            holds += 1
    vols = [rv[i] for i in starts if np.isfinite(rv[i])]
    vol_ok = None if not vols else bool(np.mean(vols) >= 1.15)
    # Count each kind of source once at full weight: ten swings at one price are one idea, not ten.
    best: dict[str, float] = {}
    for x in g:
        best[x.source] = max(best.get(x.source, 0.0), x.weight)
    recent = bool(starts) and len(b) - starts[-1] < 26 * 5
    raw = 0.75 * min(sum(best.values()), 7.0) + 0.3 * min(len(starts), 8) + 0.45 * min(holds, 5)
    raw += (0.5 if vol_ok else 0.0) + (0.4 if recent else 0.0)
    strength = 100 * (1 - math.exp(-raw / 4.5))
    side = "SUPPORT" if px <= spot else "RESISTANCE"
    return Level(
        price=round(px, 2),
        low=round(zlo, 2),
        high=round(zhi, 2),
        side=side,
        strength=round(strength, 1),
        touches=len(starts),
        holds=holds,
        volume_confirmed=vol_ok,
        status=_status(b, zlo, zhi, atr, spot),
        sources=sorted(best, key=lambda s: -best[s]),
        last_touch=datetime.fromtimestamp(int(b.ts[starts[-1]]), UTC) if starts else None,
    )


def _status(b: Bars, lo: float, hi: float, atr: float, spot: float) -> str:
    c = b.c[-9:]
    last = float(c[-1])
    was_below, was_above = bool((c[:-1] < lo).any()), bool((c[:-1] > hi).any())
    in_zone = lo - 0.05 * atr <= spot <= hi + 0.05 * atr
    broke_up = was_below and float(c.max()) > hi + 0.1 * atr and last >= lo
    broke_dn = was_above and float(c.min()) < lo - 0.1 * atr and last <= hi
    if broke_up or broke_dn:
        return "RETEST" if in_zone else "BROKEN"
    if in_zone:
        return "TESTING"
    h, low_ = b.h[-4:], b.l[-4:]
    if last < lo - 0.3 * atr and float(h.max()) >= lo:
        return "REJECTED"
    if last > hi + 0.3 * atr and float(low_.min()) <= hi:
        return "REJECTED"
    return "INTACT"


def _zones(b: Bars, rv: I.F, atr: float, spot: float) -> tuple[list[Zone], list[Zone]]:
    """A short pause followed by a hard move away: the pause is where orders were left behind."""
    dem: list[Zone] = []
    sup: list[Zone] = []
    n = len(b)
    rng = b.h - b.l
    a = I.atr(b.h, b.l, b.c)
    i = 20
    while i < n - 3:
        if not np.isfinite(a[i]) or b.day[i] != b.day[i + 3]:
            i += 1
            continue
        base_len = 0
        while base_len < 4 and i - base_len > 0 and rng[i - base_len] < 0.8 * a[i] and b.day[i - base_len] == b.day[i]:
            base_len += 1
        move = b.c[i + 3] - b.c[i]
        if base_len >= 1 and abs(move) >= 2.0 * a[i]:
            j0 = i - base_len + 1
            lo, hi = float(b.l[j0 : i + 1].min()), float(b.h[j0 : i + 1].max())
            leg = rv[i + 1 : i + 4]
            leg = leg[np.isfinite(leg)]
            vol = bool(leg.mean() >= 1.2) if len(leg) else None
            later_l, later_h = b.l[i + 4 :], b.h[i + 4 :]
            if move > 0 and hi < spot:
                fresh = not bool((later_l <= hi).any())
                if not bool((b.c[i + 4 :] < lo).any()):
                    dem.append(Zone("DEMAND", round(lo, 2), round(hi, 2), b.at(i), fresh, vol))
            elif move < 0 and lo > spot:
                fresh = not bool((later_h >= lo).any())
                if not bool((b.c[i + 4 :] > hi).any()):
                    sup.append(Zone("SUPPLY", round(lo, 2), round(hi, 2), b.at(i), fresh, vol))
            i += 3
        i += 1
    dem.sort(key=lambda z: spot - z.high)
    sup.sort(key=lambda z: z.low - spot)
    return dem[:3], sup[:3]


def level_dict(x: Level | None) -> dict[str, Any] | None:
    if x is None:
        return None
    return {f: getattr(x, f) for f in x.__slots__}
