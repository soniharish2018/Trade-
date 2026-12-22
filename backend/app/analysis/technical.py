"""Multi-timeframe technical read: per-timeframe scores, market structure, regime.

A score runs from -1 (bearish) to +1 (bullish). No single indicator can carry it: trend, structure, momentum,
VWAP position, band position and volume each hold a fixed share.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

import numpy as np

from ..domain import Regime, Trend
from . import indicators as I
from .bars import Bars, day_of, resample
from .indicators import F

TIMEFRAMES = (5, 15, 30, 60, 1440)
TF_NAME = {5: "5m", 15: "15m", 30: "30m", 60: "1h", 1440: "1D"}
DEFAULT_TF_WEIGHTS = {5: 0.10, 15: 0.30, 30: 0.15, 60: 0.25, 1440: 0.20}
PART_WEIGHTS = {"trend": 0.30, "structure": 0.25, "momentum": 0.25, "vwap": 0.10, "bands": 0.05, "volume": 0.05}


@dataclass(slots=True)
class TFSeries:
    """All features of one timeframe, as arrays. Row i uses bars 0..i only."""

    bars: Bars
    ema20: F
    ema50: F
    rsi: F
    macd: F
    macd_signal: F
    macd_hist: F
    atr: F
    adx: F
    pdi: F
    ndi: F
    bb_low: F
    bb_mid: F
    bb_high: F
    vwap: F
    rvol: F
    structure: F  # +1 HH/HL, -1 LH/LL, 0 mixed
    last_swing_high: F
    last_swing_low: F
    parts: dict[str, F]
    score: F


def _structure(b: Bars, left: int, right: int) -> tuple[F, F, F]:
    """Structure from confirmed swings. A swing at bar j becomes known at bar j+right, not before."""
    n = len(b)
    sh, sl = I.swings(b.h, b.l, left, right)
    out, lh, ll = np.zeros(n), np.full(n, np.nan), np.full(n, np.nan)
    hi_at, lo_at = {j + right: j for j in sh}, {j + right: j for j in sl}
    highs: list[float] = []
    lows: list[float] = []
    state = 0.0
    for i in range(n):
        if i in hi_at:
            highs.append(float(b.h[hi_at[i]]))
        if i in lo_at:
            lows.append(float(b.l[lo_at[i]]))
        if len(highs) >= 2 and len(lows) >= 2:
            up = (highs[-1] > highs[-2]) + (lows[-1] > lows[-2])
            state = 1.0 if up == 2 else -1.0 if up == 0 else 0.0
        if highs:
            lh[i] = highs[-1]
        if lows:
            ll[i] = lows[-1]
        out[i] = state
    return out, lh, ll


def compute(b: Bars) -> TFSeries:
    c = b.c
    e20, e50 = I.ema(c, 20), I.ema(c, 50)
    r = I.rsi(c)
    m, ms, mh = I.macd(c)
    a = I.atr(b.h, b.l, c)
    ax, pdi, ndi = I.adx(b.h, b.l, c)
    lo, mid, hi = I.bollinger(c)
    intraday = b.minutes < 1440
    vw = I.session_vwap(b.h, b.l, c, b.v, b.day) if intraday else np.full(len(b), np.nan)
    rv = I.relative_volume(b.v, b.slot) if intraday else I.relative_volume(b.v, np.zeros(len(b), dtype=np.int64))
    st, lsh, lsl = _structure(b, 3 if intraday else 2, 3 if intraday else 2)
    with np.errstate(divide="ignore", invalid="ignore"):
        slow = np.where(np.isnan(e50), 0.0, np.clip((e20 - e50) / a, -2, 2) / 2)
        parts = {
            "trend": 0.5 * np.clip((c - e20) / a, -1.5, 1.5) / 1.5 + 0.5 * slow,
            "structure": np.where(np.isnan(lsh) | np.isnan(lsl), np.nan, st),
            "momentum": 0.6 * np.clip((r - 50) / 20, -1, 1) + 0.4 * np.nan_to_num(np.clip(mh / (0.25 * a), -1, 1)),
            "vwap": np.clip((c - vw) / a, -1, 1),
            "bands": np.clip((c - mid) / (hi - mid), -1, 1),
            "volume": np.sign(c - b.o) * np.clip(rv - 1, 0, 1),
        }
    num, den = np.zeros(len(b)), np.zeros(len(b))
    for k, w in PART_WEIGHTS.items():
        ok = np.isfinite(parts[k])
        num[ok] += w * parts[k][ok]
        den[ok] += w
    score = np.where(den >= 0.5, num / np.maximum(den, 1e-9), np.nan)
    return TFSeries(b, e20, e50, r, m, ms, mh, a, ax, pdi, ndi, lo, mid, hi, vw, rv, st, lsh, lsl, parts, score)


@dataclass(slots=True)
class MultiTF:
    """Features for all timeframes built from one base series, with safe lookups in time."""

    tf: dict[int, TFSeries]

    @classmethod
    def build(cls, base: Bars, daily: Bars) -> MultiTF:
        out = {m: compute(resample(base, m)) for m in TIMEFRAMES if m != 1440 and m >= base.minutes}
        out[1440] = compute(daily)
        return cls(out)

    def index_at(self, minutes: int, t: int) -> int:
        """Last bar of this timeframe that had closed by epoch second `t`, or -1.

        A daily bar counts as closed only after its session: on day D the newest usable daily bar is D-1."""
        s = self.tf[minutes].bars
        if minutes == 1440:
            today = (t + 19800) // 86400
            return int(np.searchsorted(s.day, today, side="left")) - 1
        return int(np.searchsorted(s.close_ts, t, side="right")) - 1


@dataclass(slots=True)
class TechnicalView:
    score: float  # -100..100
    agreement: float  # 0..1, weight of timeframes pointing the same way
    trend: Trend
    strength: str
    adx: float | None
    regime: Regime
    reasons: list[str]
    timeframes: dict[str, dict[str, Any]] = field(default_factory=dict)


def _f(x: Any, nd: int = 2) -> float | None:
    return round(float(x), nd) if x is not None and np.isfinite(x) else None


def read_at(m: MultiTF, t: int, weights: dict[int, float] | None = None, *, detail: bool = True) -> TechnicalView | None:
    """The technical picture as it stood at epoch second `t`."""
    weights = weights or DEFAULT_TF_WEIGHTS
    num = den = 0.0
    scores: dict[int, float] = {}
    tfs: dict[str, dict[str, Any]] = {}
    for minutes, w in weights.items():
        s = m.tf.get(minutes)
        if s is None:
            continue
        i = m.index_at(minutes, t)
        if i < 0 or not np.isfinite(s.score[i]):
            continue
        sc = float(s.score[i])
        scores[minutes] = sc
        num += w * sc
        den += w
        if detail:
            tfs[TF_NAME[minutes]] = {
                "score": round(sc * 100),
                "close": _f(s.bars.c[i]),
                "ema20": _f(s.ema20[i]),
                "ema50": _f(s.ema50[i]),
                "rsi": _f(s.rsi[i], 1),
                "macd": _f(s.macd[i]),
                "macd_signal": _f(s.macd_signal[i]),
                "macd_hist": _f(s.macd_hist[i]),
                "atr": _f(s.atr[i]),
                "adx": _f(s.adx[i], 1),
                "bb_low": _f(s.bb_low[i]),
                "bb_mid": _f(s.bb_mid[i]),
                "bb_high": _f(s.bb_high[i]),
                "vwap": _f(s.vwap[i]),
                "relative_volume": _f(s.rvol[i]),
                "structure": {1.0: "HH/HL", -1.0: "LH/LL"}.get(float(s.structure[i]), "mixed"),
                "bar_time": int(s.bars.ts[i]),
            }
    if den < 0.45 or 15 not in scores:
        return None
    total = 100 * num / den
    sign = np.sign(total)
    agree = sum(weights[k] for k, v in scores.items() if np.sign(v) == sign and abs(v) > 0.12) / den
    s15 = m.tf[15]
    i15 = m.index_at(15, t)
    adx = _f(s15.adx[i15], 1)
    regime, why = _regime(m, t, total, adx)
    strength = "weak" if adx is None or adx < 18 else "building" if adx < 25 else "strong" if adx < 40 else "very strong"
    trend = Trend.BULLISH if total >= 20 else Trend.BEARISH if total <= -20 else Trend.SIDEWAYS
    return TechnicalView(total, agree, trend, strength, adx, regime, why, tfs)


def _regime(m: MultiTF, t: int, total: float, adx: float | None) -> tuple[Regime, list[str]]:
    s = m.tf[15]
    b = s.bars
    i = m.index_at(15, t)
    why: list[str] = []
    if i < 30:
        return Regime.SIDEWAYS, ["Not enough bars yet"]
    a = s.atr[i]
    # Range of the previous 26 bars (about one session), not counting the last two.
    lo_i, hi_i = max(0, i - 27), i - 1
    rng_hi, rng_lo = float(b.h[lo_i:hi_i].max()), float(b.l[lo_i:hi_i].min())
    rv = s.rvol[i] if np.isfinite(s.rvol[i]) else 1.0
    c = float(b.c[i])
    if c > rng_hi + 0.1 * a and rv >= 1.2:
        return Regime.BREAKOUT, [f"15m close {c:.0f} above the one-session high {rng_hi:.0f} on {rv:.1f}x usual volume"]
    if c < rng_lo - 0.1 * a and rv >= 1.2:
        return Regime.BREAKDOWN, [f"15m close {c:.0f} below the one-session low {rng_lo:.0f} on {rv:.1f}x usual volume"]
    # Reversal: the higher timeframe points one way and the 15m has just broken structure the other way.
    j = m.index_at(60, t)
    hourly = float(m.tf[60].score[j]) if j >= 0 and np.isfinite(m.tf[60].score[j]) else 0.0
    lsh, lsl = s.last_swing_high[i], s.last_swing_low[i]
    recent = b.c[max(0, i - 3) : i + 1]
    if hourly <= -0.3 and np.isfinite(lsh) and c > lsh and recent[0] <= lsh and s.rsi[i] > 55:
        return Regime.REVERSAL, [f"Hourly trend is down but 15m closed above its last swing high {lsh:.0f}"]
    if hourly >= 0.3 and np.isfinite(lsl) and c < lsl and recent[0] >= lsl and s.rsi[i] < 45:
        return Regime.REVERSAL, [f"Hourly trend is up but 15m closed below its last swing low {lsl:.0f}"]
    strong = (adx or 0) >= 25
    why.append(f"Weighted score {total:+.0f} across timeframes, ADX {adx if adx is not None else 'n/a'}")
    if total >= 20:
        return (Regime.STRONG_BULLISH if total >= 50 and strong else Regime.WEAK_BULLISH), why
    if total <= -20:
        return (Regime.STRONG_BEARISH if total <= -50 and strong else Regime.WEAK_BEARISH), why
    return Regime.SIDEWAYS, why


def thirty_day_summary(daily: Bars, fut_daily: Bars | None = None) -> dict[str, Any] | None:
    """Plain facts about the last 30 finished sessions."""
    d = daily.tail(30)
    n = len(d)
    if n < 10:
        return None
    x = np.arange(n)
    slope = float(np.polyfit(x, d.c, 1)[0])
    pct = float((d.c[-1] / d.c[0] - 1) * 100)
    chg = np.diff(d.c) / d.c[:-1] * 100
    hi_i, lo_i = int(d.h.argmax()), int(d.l.argmin())
    sh, sl = I.swings(d.h, d.l, 2, 2)
    seq_h = ["HH" if d.h[b] > d.h[a] else "LH" for a, b in pairwise(sh)]
    seq_l = ["HL" if d.l[b] > d.l[a] else "LL" for a, b in pairwise(sl)]
    upward = hi_i > lo_i
    out: dict[str, Any] = {
        "sessions": n,
        "from": day_of(int(d.day[0])).isoformat(),
        "to": day_of(int(d.day[-1])).isoformat(),
        "high": _f(d.h.max()),
        "high_date": day_of(int(d.day[hi_i])).isoformat(),
        "low": _f(d.l.min()),
        "low_date": day_of(int(d.day[lo_i])).isoformat(),
        "change_pct": round(pct, 2),
        "slope_per_day": round(slope, 1),
        "up_days": int((chg > 0).sum()),
        "down_days": int((chg < 0).sum()),
        "average_range": _f((d.h - d.l).mean()),
        "largest_up_pct": _f(chg.max()),
        "largest_down_pct": _f(chg.min()),
        "volatility_annual_pct": _f(np.std(np.diff(np.log(d.c)), ddof=1) * np.sqrt(252) * 100, 1),
        "swing_highs": seq_h,
        "swing_lows": seq_l,
        "fibonacci": {k: round(v, 2) for k, v in I.fibonacci(float(d.l.min()), float(d.h.max()), upward).items()},
        "fibonacci_leg": "up" if upward else "down",
        "closes": [round(float(v), 2) for v in d.c],
        "dates": [day_of(int(v)).isoformat() for v in d.day],
    }
    if fut_daily is not None and len(fut_daily) >= 10 and fut_daily.v[-10:].mean() > 0:
        v = fut_daily.tail(30).v
        half = len(v) // 2
        out["futures_volume_trend_pct"] = _f((v[half:].mean() / max(v[:half].mean(), 1) - 1) * 100, 1)
    return out
