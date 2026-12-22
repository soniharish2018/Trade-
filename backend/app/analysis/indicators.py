"""Technical indicators on plain numpy arrays.

Every function is causal: element i depends only on elements 0..i. The back-tester relies on this and a test
enforces it by changing the future and checking that the past does not move.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

F = NDArray[np.float64]


def ema(x: F, n: int) -> F:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    a = 2.0 / (n + 1)
    out[n - 1] = x[:n].mean()
    for i in range(n, len(x)):
        out[i] = out[i - 1] + a * (x[i] - out[i - 1])
    return out


def sma(x: F, n: int) -> F:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        c = np.cumsum(np.insert(x, 0, 0.0))
        out[n - 1 :] = (c[n:] - c[:-n]) / n
    return out


def rolling_std(x: F, n: int) -> F:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        w = np.lib.stride_tricks.sliding_window_view(x, n)
        out[n - 1 :] = w.std(axis=1)
    return out


def _wilder(x: F, n: int, start: int) -> F:
    """Wilder smoothing seeded with the simple mean of x[start:start+n]."""
    out = np.full(len(x), np.nan)
    if len(x) < start + n:
        return out
    i0 = start + n - 1
    out[i0] = x[start : start + n].mean()
    for i in range(i0 + 1, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def rsi(close: F, n: int = 14) -> F:
    d = np.diff(close, prepend=close[:1])
    up, dn = _wilder(np.maximum(d, 0), n, 1), _wilder(np.maximum(-d, 0), n, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = np.where(dn > 0, up / dn, np.inf)
        out = 100 - 100 / (1 + rs)
    out = np.where((up == 0) & (dn == 0), 50.0, out)
    return np.where(np.isnan(up), np.nan, out)


def macd(close: F, fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[F, F, F]:
    line = ema(close, fast) - ema(close, slow)
    sig = np.full(len(close), np.nan)
    k = slow - 1
    if len(close) >= k + signal:
        sig[k:] = ema(line[k:], signal)
    return line, sig, line - sig


def true_range(h: F, lo: F, c: F) -> F:
    pc = np.concatenate(([c[0]], c[:-1])) if len(c) else c
    return np.maximum(h - lo, np.maximum(np.abs(h - pc), np.abs(lo - pc)))


def atr(h: F, lo: F, c: F, n: int = 14) -> F:
    return _wilder(true_range(h, lo, c), n, 0)


def adx(h: F, lo: F, c: F, n: int = 14) -> tuple[F, F, F]:
    """ADX, +DI, -DI."""
    if len(c) < 2:
        nan = np.full(len(c), np.nan)
        return nan, nan.copy(), nan.copy()
    up, dn = np.diff(h, prepend=h[:1]), -np.diff(lo, prepend=lo[:1])
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    ndm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = _wilder(true_range(h, lo, c), n, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi = 100 * _wilder(pdm, n, 1) / tr
        ndi = 100 * _wilder(ndm, n, 1) / tr
        dx = 100 * np.abs(pdi - ndi) / (pdi + ndi)
    dx = np.where(np.isfinite(dx), dx, 0.0)
    out = _wilder(dx, n, n)
    return out, pdi, ndi


def bollinger(close: F, n: int = 20, k: float = 2.0) -> tuple[F, F, F]:
    mid, sd = sma(close, n), rolling_std(close, n)
    return mid - k * sd, mid, mid + k * sd


def session_vwap(h: F, lo: F, c: F, v: F, session: NDArray[np.int64]) -> F:
    """VWAP restarted at every session. An index has no volume of its own, so callers pass the near-month
    future's volume here. A session with no volume yet gives NaN rather than a made-up average."""
    tp = (h + lo + c) / 3
    out = np.full(len(c), np.nan)
    pv = vv = 0.0
    prev = None
    for i in range(len(c)):
        if session[i] != prev:
            pv = vv = 0.0
            prev = session[i]
        pv += tp[i] * v[i]
        vv += v[i]
        if vv > 0:
            out[i] = pv / vv
    return out


def relative_volume(v: F, slot: NDArray[np.int64], days: int = 10) -> F:
    """Volume against the average of the same time slot on previous days. Intraday volume is U-shaped, so a plain
    rolling average would call every opening bar a volume breakout."""
    out = np.full(len(v), np.nan)
    hist: dict[int, list[float]] = {}
    for i in range(len(v)):
        past = hist.setdefault(int(slot[i]), [])
        if len(past) >= 3:
            m = float(np.mean(past[-days:]))
            if m > 0:
                out[i] = v[i] / m
        if v[i] > 0:
            past.append(float(v[i]))
    return out


def swings(h: F, lo: F, left: int = 3, right: int = 3) -> tuple[list[int], list[int]]:
    """Fractal swing highs and lows. The last `right` bars can never be swings: a swing is only known once the
    bars to its right exist, so nothing here is confirmed early."""
    highs: list[int] = []
    lows: list[int] = []
    for i in range(left, len(h) - right):
        wh, wl = h[i - left : i + right + 1], lo[i - left : i + right + 1]
        if h[i] == wh.max() and h[i] > h[i - left : i].max():
            highs.append(i)
        if lo[i] == wl.min() and lo[i] < lo[i - left : i].min():
            lows.append(i)
    return highs, lows


def pivots(high: float, low: float, close: float) -> dict[str, float]:
    """Classic floor pivots from the previous session."""
    p = (high + low + close) / 3
    return {
        "P": p,
        "R1": 2 * p - low,
        "S1": 2 * p - high,
        "R2": p + (high - low),
        "S2": p - (high - low),
        "R3": high + 2 * (p - low),
        "S3": low - 2 * (high - p),
    }


def fibonacci(swing_low: float, swing_high: float, upward: bool) -> dict[str, float]:
    """Retracement levels of the last major leg."""
    span = swing_high - swing_low
    ratios = (0.236, 0.382, 0.5, 0.618, 0.786)
    if upward:
        return {f"{r:.3f}": swing_high - span * r for r in ratios}
    return {f"{r:.3f}": swing_low + span * r for r in ratios}


def realised_vol(close: F, n: int = 20, per_year: float = 252.0) -> F:
    """Annualised standard deviation of log returns, percent."""
    r = np.diff(np.log(close), prepend=np.nan)
    out = np.full(len(close), np.nan)
    if len(close) > n:
        w = np.lib.stride_tricks.sliding_window_view(r[1:], n)
        out[n:] = w.std(axis=1, ddof=1) * np.sqrt(per_year) * 100
    return out
