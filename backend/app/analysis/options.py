"""Option maths and option-chain analytics.

Pricing is Black-76 on the forward implied by put-call parity at the money, so index dividends and carry are taken
from the market instead of assumed. Units used everywhere: IV in percent, theta per calendar day, vega per IV point.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..clock import expiry_datetime
from ..domain import OptionChain, OptionQuote

SQRT2PI = math.sqrt(2 * math.pi)
YEAR_S = 365.0 * 86400


def _pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / SQRT2PI


def _cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2))


def years_to(expiry_ts: datetime, now: datetime) -> float:
    return max((expiry_ts - now).total_seconds(), 60.0) / YEAR_S


def price(fwd: float, k: float, t: float, iv: float, side: str, r: float) -> float:
    s = iv / 100 * math.sqrt(t)
    df = math.exp(-r * t)
    if s <= 0:
        return df * max(fwd - k, 0.0) if side == "CE" else df * max(k - fwd, 0.0)
    d1 = math.log(fwd / k) / s + s / 2
    d2 = d1 - s
    if side == "CE":
        return df * (fwd * _cdf(d1) - k * _cdf(d2))
    return df * (k * _cdf(-d2) - fwd * _cdf(-d1))


@dataclass(frozen=True, slots=True)
class Greeks:
    delta: float
    gamma: float
    theta: float
    vega: float


def greeks(fwd: float, k: float, t: float, iv: float, side: str, r: float) -> Greeks:
    sq = math.sqrt(t)
    s = iv / 100 * sq
    d1 = math.log(fwd / k) / s + s / 2
    df = math.exp(-r * t)
    delta = df * (_cdf(d1) if side == "CE" else _cdf(d1) - 1)
    gamma = df * _pdf(d1) / (fwd * s)
    vega = df * fwd * _pdf(d1) * sq / 100
    decay = -df * fwd * _pdf(d1) * (iv / 100) / (2 * sq)
    carry = r * price(fwd, k, t, iv, side, r)
    return Greeks(delta, gamma, (decay + carry) / 365, vega)


def implied_vol(px: float, fwd: float, k: float, t: float, side: str, r: float) -> float | None:
    """Percent. None when the price is below intrinsic or no volatility explains it."""
    df = math.exp(-r * t)
    intrinsic = df * (max(fwd - k, 0.0) if side == "CE" else max(k - fwd, 0.0))
    cap = df * (fwd if side == "CE" else k)
    if not (intrinsic + 1e-6 < px < cap):
        return None
    lo, hi = 0.5, 400.0
    if price(fwd, k, t, hi, side, r) < px or price(fwd, k, t, lo, side, r) > px:
        return None
    iv = 20.0
    for _ in range(60):
        diff = price(fwd, k, t, iv, side, r) - px
        if abs(diff) < 1e-7:
            return iv
        lo, hi = (lo, iv) if diff > 0 else (iv, hi)
        v = greeks(fwd, k, t, iv, side, r).vega
        step = iv - diff / v if v > 1e-10 else (lo + hi) / 2
        iv = step if lo < step < hi else (lo + hi) / 2  # Newton, falling back to bisection
    return iv


def mid(q: OptionQuote) -> float | None:
    """Mid when the book is sane, else last trade."""
    sp = q.spread_pct
    if sp is not None and sp < 15 and q.bid and q.ask:
        return (q.bid + q.ask) / 2
    return q.ltp


def implied_forward(chain: OptionChain, t: float, r: float) -> float:
    """Median parity forward over the strikes nearest the money. Falls back to the future, then the spot."""
    ref = chain.future or chain.spot
    est: list[float] = []
    for k in sorted(chain.strikes(), key=lambda x: abs(x - ref))[:5]:
        c, p = chain.get(k, "CE"), chain.get(k, "PE")
        cm, pm = (mid(c) if c else None), (mid(p) if p else None)
        if cm and pm:
            est.append(k + (cm - pm) * math.exp(r * t))
    if len(est) >= 3:
        f = sorted(est)[len(est) // 2]
        if abs(f / chain.spot - 1) < 0.03:
            return f
    return ref


def fill_greeks(chain: OptionChain, r: float, now: datetime | None = None) -> float:
    """Compute IV and Greeks for every quote with a usable price, the same way for every provider. A quote whose
    price cannot be explained keeps the provider's own numbers. Returns the forward used."""
    now = now or chain.ts
    t = years_to(expiry_datetime(chain.expiry), now)
    fwd = implied_forward(chain, t, r)
    for q in chain.quotes:
        px = mid(q)
        if not px or q.strike <= 0:
            continue
        iv = implied_vol(px, fwd, q.strike, t, q.side, r)
        if iv is None:
            continue
        g = greeks(fwd, q.strike, t, iv, q.side, r)
        q.iv, q.delta, q.gamma, q.theta, q.vega = iv, g.delta, g.gamma, g.theta, g.vega
    return fwd


# ---------- chain analytics ----------


def max_pain(chain: OptionChain) -> float | None:
    """Strike at which option writers would pay out least at expiry."""
    legs = [(q.strike, q.side, q.oi) for q in chain.quotes if q.oi]
    ks = chain.strikes()
    if len(legs) < 10:
        return None

    def pain(s: float) -> float:
        return sum(oi * (max(s - k, 0) if side == "CE" else max(k - s, 0)) for k, side, oi in legs)

    return min(ks, key=pain)


def _sum(qs: Sequence[OptionQuote], side: str, attr: str) -> float:
    return float(sum(getattr(q, attr) or 0 for q in qs if q.side == side))


def buildup(q: OptionQuote) -> str | None:
    """Premium change against OI change since yesterday."""
    if q.oi_change is None or not q.prev_oi or not q.close or not q.ltp:
        return None
    d_oi, d_px = q.oi_change / q.prev_oi, q.ltp / q.close - 1
    if abs(d_oi) < 0.03 or abs(d_px) < 0.02:
        return "FLAT"
    if d_oi > 0:
        return "LONG_BUILDUP" if d_px > 0 else "SHORT_BUILDUP"
    return "SHORT_COVERING" if d_px > 0 else "LONG_UNWINDING"


@dataclass(slots=True)
class ChainView:
    """Everything the app and the signal engine need from one chain."""

    spot: float
    forward: float
    atm: float
    atm_iv: float | None
    pcr_oi: float | None
    pcr_volume: float | None
    pcr_oi_change: float | None
    max_pain: float | None
    call_wall: float | None  # strongest call writing at or above spot
    put_wall: float | None  # strongest put writing at or below spot
    call_writing: list[dict[str, float]] = field(default_factory=list)
    put_writing: list[dict[str, float]] = field(default_factory=list)
    expected_move: float | None = None  # ATM straddle, points
    skew: float | None = None  # IV of 25-delta put minus call
    breakout_strike: float | None = None
    breakdown_strike: float | None = None
    buildups: dict[str, dict[str, str]] = field(default_factory=dict)
    score: float | None = None
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def analyse_chain(chain: OptionChain, r: float, band: float = 0.03) -> ChainView:
    """Score is -100..100, positive is bullish. It blends several readings on purpose: open interest or PCR alone
    is not a reason to buy anything."""
    fwd = fill_greeks(chain, r)
    spot = chain.spot
    atm = min(chain.strikes(), key=lambda k: abs(k - fwd))
    near = [q for q in chain.quotes if abs(q.strike / spot - 1) <= band]
    c_oi, p_oi = _sum(near, "CE", "oi"), _sum(near, "PE", "oi")
    c_v, p_v = _sum(near, "CE", "volume"), _sum(near, "PE", "volume")
    have_change = sum(q.oi_change is not None for q in near) >= max(6, len(near) // 2)

    def walls(side: str, above: bool) -> list[dict[str, float]]:
        qs = [q for q in near if q.side == side and q.oi and (q.strike >= spot if above else q.strike <= spot)]
        qs.sort(key=lambda q: q.oi or 0, reverse=True)
        return [{"strike": q.strike, "oi": q.oi or 0, "oi_change": q.oi_change or 0} for q in qs[:3]]

    cw, pw = walls("CE", True), walls("PE", False)
    ce, pe = chain.get(atm, "CE"), chain.get(atm, "PE")
    ivs = [q.iv for q in (ce, pe) if q and q.iv]
    straddle = (mid(ce) or 0) + (mid(pe) or 0) if ce and pe else 0.0
    v = ChainView(
        spot=spot,
        forward=fwd,
        atm=atm,
        atm_iv=sum(ivs) / len(ivs) if ivs else None,
        pcr_oi=p_oi / c_oi if c_oi else None,
        pcr_volume=p_v / c_v if c_v else None,
        pcr_oi_change=None,
        max_pain=max_pain(chain),
        call_wall=cw[0]["strike"] if cw else None,
        put_wall=pw[0]["strike"] if pw else None,
        call_writing=cw,
        put_writing=pw,
        expected_move=straddle or None,
    )
    for q in near:
        b = buildup(q)
        if b:
            v.buildups.setdefault(f"{q.strike:g}", {})[q.side] = b

    parts: list[tuple[float, float]] = []  # (weight, score in -1..1)
    if v.pcr_oi:
        s = _clip((v.pcr_oi - 1.0) / 0.5)
        parts.append((0.25, s))
        v.reasons.append(f"PCR (OI, near strikes) {v.pcr_oi:.2f}")
    if have_change:
        dc = sum(q.oi_change or 0 for q in near if q.side == "CE")
        dp = sum(q.oi_change or 0 for q in near if q.side == "PE")
        base = (c_oi + p_oi) or 1.0
        s = _clip((dp - dc) / base * 5)
        parts.append((0.35, s))
        v.pcr_oi_change = dp / dc if dc > 0 and dp > 0 else None
        who = "puts" if dp > dc else "calls"
        v.reasons.append(f"More new open interest in {who}: puts {dp:+,.0f}, calls {dc:+,.0f}")
        up = _strongest(near, "CE", spot, True)
        dn = _strongest(near, "PE", spot, False)
        v.breakout_strike, v.breakdown_strike = up, dn
    else:
        v.notes.append("Change in open interest needs yesterday's close; not available yet")
    if v.call_wall and v.put_wall and v.call_wall > v.put_wall:
        pos = (spot - v.put_wall) / (v.call_wall - v.put_wall)  # 0 at put wall, 1 at call wall
        parts.append((0.20, _clip((0.5 - pos) * 1.2)))
        v.reasons.append(f"Put writers at {v.put_wall:g}, call writers at {v.call_wall:g}")
    c25, p25 = _by_delta(near, "CE", 0.25), _by_delta(near, "PE", -0.25)
    if c25 and p25 and c25.iv and p25.iv:
        v.skew = p25.iv - c25.iv
        parts.append((0.20, _clip(-(v.skew - 1.5) / 4)))  # a mild put premium is normal for an index
        v.reasons.append(f"25-delta put IV minus call IV {v.skew:+.1f}")
    if parts:
        v.score = 100 * sum(w * s for w, s in parts) / sum(w for w, _ in parts)
    return v


def _strongest(qs: Sequence[OptionQuote], side: str, spot: float, above: bool) -> float | None:
    """Strike where writers are being forced out: OI falling while the premium rises."""
    c = [
        q
        for q in qs
        if q.side == side and buildup(q) == "SHORT_COVERING" and (q.strike >= spot * 0.998 if above else q.strike <= spot * 1.002)
    ]
    return min(c, key=lambda q: q.oi_change or 0).strike if c else None


def _by_delta(qs: Sequence[OptionQuote], side: str, target: float) -> OptionQuote | None:
    c = [q for q in qs if q.side == side and q.delta is not None and q.iv]
    if not c:
        return None
    best = min(c, key=lambda q: abs((q.delta or 0) - target))
    return best if abs((best.delta or 0) - target) < 0.1 else None


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def percentile_rank(history: Sequence[float], value: float) -> float | None:
    """Share of past readings below the current one, percent."""
    h = [x for x in history if x and x > 0]
    return 100.0 * sum(x < value for x in h) / len(h) if len(h) >= 60 else None


def view_dict(v: ChainView) -> dict[str, Any]:
    return {f: getattr(v, f) for f in v.__slots__}
