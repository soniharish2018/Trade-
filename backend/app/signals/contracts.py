"""From an index setup to a contract: expiry, strike, entry zone, premium stop and targets.

ATM or slightly in the money by delta, checked for spread, open interest and volume. Premium levels are priced by
moving the index to each level and letting time pass, so decay is inside the risk-reward figure.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from ..analysis import options as O
from ..clock import MarketClock, expiry_datetime
from ..domain import OptionChain, OptionQuote
from .charges import round_trip_per_unit
from .params import StrategyParams
from .setup import Setup

TICK = 0.05


@dataclass(slots=True)
class OptionPlan:
    side: str
    strike: float
    expiry: date
    lot_size: int
    contract_key: str | None
    symbol: str | None
    entry_low: float
    entry_high: float
    stop_loss: float
    target1: float
    target2: float
    risk_reward: float  # to target 1, after costs
    risk_reward2: float
    risk_per_lot: float
    detail: dict[str, Any]


def tick(x: float) -> float:
    return round(round(x / TICK) * TICK, 2)


def pick_expiry(expiries: list[date], today: date, clock: MarketClock, p: StrategyParams, monthly_only: bool) -> date | None:
    """Nearest expiry with enough sessions left. Expiry-day options are never recommended: decay and gamma are at
    their worst and the stop cannot be relied on."""
    need = p.min_sessions_monthly if monthly_only else p.min_sessions_weekly
    for e in sorted(expiries):
        if e <= today:
            continue
        n, d = 0, today
        while d < e:
            d = clock.next_trading_day(d)
            n += 1
            if n >= need:
                break
        if n >= need:
            return e
    return None


def is_monthly_only(expiries: list[date]) -> bool:
    xs = sorted(expiries)[:3]
    return len(xs) < 2 or (xs[1] - xs[0]).days > 10


def choose_contract(chain: OptionChain, s: Setup, p: StrategyParams, r: float, now: datetime) -> OptionPlan | str:
    """A plan, or the reason there is none."""
    fwd = O.fill_greeks(chain, r, now)
    lot = chain.lot_size
    if lot <= 0:
        return "Lot size unknown for this contract"
    pool: list[tuple[float, OptionQuote]] = []
    why: dict[str, int] = {}

    def no(reason: str) -> None:
        why[reason] = why.get(reason, 0) + 1

    for q in chain.quotes:
        if q.side != s.side or q.delta is None or q.iv is None:
            continue
        d = abs(q.delta)
        if not p.delta_min <= d <= p.delta_max:
            continue
        if q.bid is None or q.ask is None or q.spread_pct is None:
            no("no live bid and offer")
        elif q.spread_pct > p.max_spread_pct:
            no(f"spread {q.spread_pct:.1f}% is too wide")
        elif (q.oi or 0) < p.min_oi_lots * lot or (q.volume or 0) < p.min_volume_lots * lot:
            no("too little open interest or volume")
        elif q.ask < p.min_premium:
            no("premium too small")
        else:
            pool.append((abs(d - p.delta_target) + 0.03 * q.spread_pct, q))
    if not pool:
        return "No tradable strike near the money" + (f": {max(why, key=lambda k: why[k])}" if why else "")
    q = min(pool, key=lambda x: x[0])[1]
    return price_plan(q, s, p, r, now, chain.expiry, lot, fwd)


def price_plan(
    q: OptionQuote, s: Setup, p: StrategyParams, r: float, now: datetime, expiry: date, lot: int, fwd: float
) -> OptionPlan | str:
    assert q.iv is not None and q.ask is not None
    t0 = O.years_to(expiry_datetime(expiry), now)
    minute = 60 / O.YEAR_S

    def at(level: float, minutes: float) -> float:
        return O.price(fwd + (level - s.entry), q.strike, max(t0 - minutes * minute, minute), q.iv or 0, q.side, r)

    model_now = at(s.entry, 0)
    entry = q.ask  # a buyer pays the offer
    shift = entry - model_now
    stop = tick(max(at(s.stop, 20) + min(shift, 0), TICK))
    t1 = tick(at(s.target1, 45))
    t2 = tick(at(s.target2, 90))
    # Paying up to a tenth of the way to the stop is acceptable; beyond that the trade has changed.
    entry_hi = tick(entry + 0.10 * (entry - stop))
    entry_lo = tick(entry - 0.30 * (entry - stop))
    cost = round_trip_per_unit(entry, lot, expiry, q.side, s.metrics.get("exchange", "NSE"), now.date())
    risk = entry - stop + cost
    if risk <= 0 or t1 <= entry:
        return "Premium would not gain enough by target 1 once decay is counted"
    rr1, rr2 = (t1 - entry - cost) / risk, (t2 - entry - cost) / risk
    if rr1 < p.min_risk_reward:
        return f"Risk-reward {rr1:.2f} after decay and costs is below {p.min_risk_reward:.2f}"
    hold = O.price(fwd, q.strike, max(t0 - 60 * minute, minute), q.iv, q.side, r)
    return OptionPlan(
        side=q.side,
        strike=q.strike,
        expiry=expiry,
        lot_size=lot,
        contract_key=q.provider_key,
        symbol=q.symbol,
        entry_low=entry_lo,
        entry_high=entry_hi,
        stop_loss=stop,
        target1=t1,
        target2=t2,
        risk_reward=round(rr1, 2),
        risk_reward2=round(rr2, 2),
        risk_per_lot=round(risk * lot, 0),
        detail={
            "ltp": q.ltp,
            "bid": q.bid,
            "ask": q.ask,
            "spread_pct": round(q.spread_pct or 0, 2),
            "iv": round(q.iv, 1),
            "delta": round(q.delta or 0, 2),
            "theta_per_day": round(q.theta or 0, 2),
            "vega": round(q.vega or 0, 2),
            "oi": q.oi,
            "volume": q.volume,
            "decay_next_hour": round(hold - model_now, 2),
            "cost_per_unit": round(cost, 2),
        },
    )
