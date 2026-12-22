"""Index-level decision: is there a CE or PE setup right now, and what would prove it wrong?

Pure function of its input. The live engine and the back-tester both call `find_setup`, so a back-test measures the
rules that actually run. Decisions use finished bars only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ..analysis.levels import Level, LevelMap
from ..analysis.technical import MultiTF, TechnicalView
from ..domain import Action
from .params import StrategyParams

PASS, FAIL, UNKNOWN, NEUTRAL = "PASS", "FAIL", "UNKNOWN", "NEUTRAL"


@dataclass(slots=True)
class Check:
    id: str
    label: str
    state: str
    detail: str


@dataclass(slots=True)
class SetupInput:
    index: str
    t: int  # epoch seconds
    mtf: MultiTF
    levels: LevelMap
    tech: TechnicalView
    params: StrategyParams
    news: float | None = None
    options: float | None = None
    global_: float | None = None


@dataclass(slots=True)
class Setup:
    action: Action
    direction: int  # +1, -1, 0
    confidence: float
    checklist: list[Check] = field(default_factory=list)
    trigger: Level | None = None
    entry: float = 0.0
    stop: float = 0.0
    target1: float = 0.0
    target2: float = 0.0
    reasons: list[str] = field(default_factory=list)
    waiting_for: list[str] = field(default_factory=list)
    invalidation: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def side(self) -> str:
        return "CE" if self.direction > 0 else "PE"


def _nz(x: float, default: float = 0.0) -> float:
    return float(x) if np.isfinite(x) else default


@dataclass(slots=True)
class _Break:
    level: Level
    bar: int
    rvol: float | None


def _find_break(x: SetupInput, d: int, i5: int, buffer: float) -> _Break | None:
    """Strongest level crossed by a 5m close within the look-back and held since."""
    s = x.mtf.tf[5]
    c = s.bars.c
    best: _Break | None = None
    first = max(1, i5 - x.params.breakout_lookback + 1)
    for lv in x.levels.levels:
        if lv.strength < x.params.min_level_strength:
            continue
        edge = lv.high + buffer if d > 0 else lv.low - buffer
        back = lv.low if d > 0 else lv.high
        if d * (c[i5] - (lv.high if d > 0 else lv.low)) <= 0:
            continue
        for j in range(i5, first - 1, -1):
            if d * (c[j] - edge) > 0 and d * (c[j - 1] - edge) <= 0:
                if (d * (c[j : i5 + 1] - back) >= 0).all():
                    vols = [s.rvol[k] for k in range(j, min(j + 2, i5 + 1)) if np.isfinite(s.rvol[k])]
                    b = _Break(lv, j, max(vols) if vols else None)
                    if best is None or lv.strength > best.level.strength:
                        best = b
                break
    return best


def _evaluate(x: SetupInput, d: int) -> Setup:
    p = x.params
    s5, s15 = x.mtf.tf[5], x.mtf.tf[15]
    i5, i15, i60 = x.mtf.index_at(5, x.t), x.mtf.index_at(15, x.t), x.mtf.index_at(60, x.t)
    spot = float(s5.bars.c[i5])
    atr = _nz(s15.atr[i15], x.levels.atr15)
    up = d > 0
    word, level_word = ("bullish", "resistance") if up else ("bearish", "support")
    checks: list[Check] = []

    # 1. Structure
    hourly = _nz(x.mtf.tf[60].score[i60]) if i60 >= 0 else 0.0
    st15 = float(s15.structure[i15])
    ok = d * x.tech.score >= p.min_structure_score and d * st15 >= 0 and d * hourly > -0.10
    shape = {1.0: "higher highs and higher lows", -1.0: "lower highs and lower lows"}.get(st15, "mixed swings")
    checks.append(
        Check("structure", f"Price structure is {word}", PASS if ok else FAIL,
              f"Score {x.tech.score:+.0f}, 15m shows {shape}, 1h score {hourly * 100:+.0f}")
    )

    # 2. Break of a significant level
    buffer = p.breakout_buffer_atr * atr
    br = _find_break(x, d, i5, buffer)
    near = x.levels.immediate("RESISTANCE" if up else "SUPPORT", p.min_level_strength)
    if br:
        checks.append(
            Check("breakout", f"Price broke a significant {level_word}", PASS,
                  f"5m close beyond {br.level.price:,.0f} (strength {br.level.strength:.0f}, {br.level.sources[0]})")
        )
    else:
        checks.append(
            Check("breakout", f"Price broke a significant {level_word}", FAIL,
                  f"Needs a 5m close {'above' if up else 'below'} {near.high if up else near.low:,.0f}" if near
                  else f"No {level_word} of enough strength nearby")
        )

    # 3. Volume on the break
    rv = br.rvol if br else None
    if br is None:
        checks.append(Check("volume", "Volume confirms the break", FAIL, "No break to confirm"))
    elif rv is None:
        checks.append(Check("volume", "Volume confirms the break", UNKNOWN, "Futures volume not available"))
    else:
        checks.append(
            Check("volume", "Volume confirms the break", PASS if rv >= p.min_relative_volume else FAIL,
                  f"Futures volume {rv:.1f}x normal for this time of day (needs {p.min_relative_volume:.1f}x)")
        )

    # 4. VWAP
    k = p.vwap_bars
    vw, cl = s5.vwap[i5 - k + 1 : i5 + 1], s5.bars.c[i5 - k + 1 : i5 + 1]
    if len(vw) < k or not np.isfinite(vw).all():
        checks.append(Check("vwap", f"Price holds {'above' if up else 'below'} VWAP", UNKNOWN, "VWAP not available"))
    else:
        ok = bool((d * (cl - vw) > 0).all())
        checks.append(
            Check("vwap", f"Price holds {'above' if up else 'below'} VWAP", PASS if ok else FAIL,
                  f"{spot:,.0f} against VWAP {vw[-1]:,.0f} over the last {k} five-minute closes")
        )

    # 5. Momentum
    rsi = _nz(s15.rsi[i15], 50.0)
    h15, h5, h5p = _nz(s15.macd_hist[i15]), _nz(s5.macd_hist[i5]), _nz(s5.macd_hist[i5 - 1])
    lo, hi = (p.rsi_low, p.rsi_high) if up else (100 - p.rsi_high, 100 - p.rsi_low)
    macd_ok = d * h15 > 0 or (d * h5 > 0 and d * (h5 - h5p) > 0)
    checks.append(
        Check("momentum", f"Momentum is {word}", PASS if lo <= rsi <= hi and macd_ok else FAIL,
              f"RSI {rsi:.0f} (needs {lo:.0f}-{hi:.0f}), MACD histogram 15m {h15:+.1f}")
    )

    # 6-7. News and options: support, neutral, or conflict
    def soft(cid: str, label: str, score: float | None, veto: float) -> Check:
        if score is None:
            return Check(cid, label, UNKNOWN, "Not available")
        v = d * score
        state = PASS if v >= 10 else FAIL if v <= -veto else NEUTRAL
        return Check(cid, label, state, f"Score {score:+.0f}")

    checks.append(soft("news", "News supports the direction", x.news, p.news_veto))
    checks.append(soft("options", "Option chain supports the direction", x.options, p.options_veto))

    by = {c.id: c for c in checks}
    core = ("structure", "breakout", "volume", "vwap", "momentum")
    core_pass = sum(by[c].state == PASS for c in core)
    conflicts = [by[c] for c in ("news", "options") if by[c].state == FAIL]
    if x.global_ is not None and d * x.global_ <= -p.global_veto:
        conflicts.append(Check("global", "Global markets", FAIL, f"Score {x.global_:+.0f}"))

    out = Setup(Action.NO_TRADE, d, 0.0, checks, entry=spot)
    out.metrics = {"atr15": round(atr, 2), "core_pass": core_pass, "relative_volume": rv, "rsi15": round(rsi, 1)}
    out.confidence = _confidence(x, d, br, rv)

    if core_pass == len(core) and br is not None:
        out.trigger = br.level
        _plan(out, x, d, br.level, spot, atr)
        dist = d * (spot - (br.level.high if up else br.level.low))
        if conflicts:
            out.action = Action.WAIT
            out.waiting_for = [f"{c.label}: {c.detail} is against the trade" for c in conflicts]
        elif dist > p.max_chase_atr * atr:
            out.action = Action.WAIT
            out.waiting_for = [f"Price is {dist:,.0f} points past {br.level.price:,.0f}; wait for a pullback"]
        elif not _room(x, d, spot, abs(spot - out.stop)):
            out.action = Action.WAIT
            out.waiting_for = [f"Next {level_word} is too close to leave room for a target"]
        elif out.confidence < p.min_confidence:
            out.action = Action.WAIT
            out.waiting_for = [f"Setup quality {out.confidence:.0f} is below the minimum {p.min_confidence:.0f}"]
        else:
            out.action = Action.BUY_CE if up else Action.BUY_PE
            out.reasons = [f"{c.label}: {c.detail}" for c in checks if c.state == PASS]
    elif by["structure"].state == PASS and core_pass >= 3:
        out.action = Action.WAIT
        out.waiting_for = [f"{by[c].label}: {by[c].detail}" for c in core if by[c].state != PASS]
    return out


def _room(x: SetupInput, d: int, spot: float, risk: float) -> bool:
    ahead = [
        lv for lv in x.levels.levels
        if lv.strength >= x.params.min_level_strength + 5 and d * ((lv.low if d > 0 else lv.high) - spot) > 0
    ]
    if not ahead:
        return True
    nxt = min(ahead, key=lambda lv: abs(lv.price - spot))
    return abs((nxt.low if d > 0 else nxt.high) - spot) >= x.params.min_room_r * risk


def _plan(out: Setup, x: SetupInput, d: int, lv: Level, spot: float, atr: float) -> None:
    p = x.params
    raw = d * (spot - (lv.low if d > 0 else lv.high)) + p.stop_buffer_atr * atr
    risk = min(max(raw, p.min_stop_atr * atr), p.max_stop_atr * atr)
    out.stop = spot - d * risk
    t1 = p.target1_r * risk
    ahead = sorted(
        abs((z.low if d > 0 else z.high) - spot)
        for z in x.levels.levels
        if z.strength >= p.min_level_strength + 5 and d * ((z.low if d > 0 else z.high) - spot) > 0
    )
    if ahead and p.min_room_r * risk <= ahead[0] < t1:
        t1 = ahead[0]  # take the first target at the level, not beyond it
    t2 = max(p.target2_r * risk, t1 * 1.3)
    out.target1, out.target2 = spot + d * t1, spot + d * t2
    side = "below" if d > 0 else "above"
    out.invalidation = [
        f"A 5-minute close {side} {out.stop:,.0f}",
        f"Price falls back {side} {lv.price:,.0f} and stays there for two 5-minute closes",
        f"Three 5-minute closes {side} VWAP",
        f"Not at target 1 within {p.max_hold_minutes} minutes",
    ]


def _confidence(x: SetupInput, d: int, br: _Break | None, rv: float | None) -> float:
    """Setup quality, 0-100: how well the evidence lines up. It is not a probability of profit."""
    c = lambda v, lo=0.0, hi=1.0: max(lo, min(hi, v))  # noqa: E731
    got = 28 * c((d * x.tech.score - 20) / 50) + 12 * x.tech.agreement * (d * x.tech.score > 0)
    got += 6 * c(((x.tech.adx or 15) - 15) / 20)
    got += 14 * c((br.level.strength - 35) / 50) if br else 0
    got += 10 * c((rv - 1.2) / 1.5) if rv is not None else 0
    full, missing = 70.0, 0
    for score, w in ((x.options, 14), (x.news, 8), (x.global_, 8)):
        if score is None:
            missing += 1
            continue
        full += w
        got += w * c(d * score / 60, -0.5, 1.0)
    return round(c(100 * got / full * (1 - 0.05 * missing), 0, 100), 1)


def find_setup(x: SetupInput) -> Setup:
    """Better of the two sides. BUY beats WAIT beats NO TRADE; within a kind, more passed checks win."""
    i5, i15 = x.mtf.index_at(5, x.t), x.mtf.index_at(15, x.t)
    if i5 < 30 or i15 < 30:
        return Setup(Action.NO_TRADE, 0, 0.0, reasons=["Not enough price history yet"])
    rank = {Action.BUY_CE: 2, Action.BUY_PE: 2, Action.WAIT: 1, Action.NO_TRADE: 0}
    a, b = _evaluate(x, +1), _evaluate(x, -1)
    best = max((a, b), key=lambda s: (rank[s.action], s.metrics.get("core_pass", 0), s.confidence))
    if best.action is Action.NO_TRADE:
        best.reasons = [f"{c.label}: {c.detail}" for c in best.checklist if c.state != PASS][:3]
    return best
