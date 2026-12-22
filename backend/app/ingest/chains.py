"""Live option chain. A REST snapshot every minute gives yesterday's open interest and closes; the socket moves
every price, bid, offer, volume and open interest in between."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any

from ..analysis.options import analyse_chain, percentile_rank, view_dict
from ..clock import ist_day
from ..domain import VIX_KEY, IndexCode, OptionChain, fut_key, idx_key, opt_key, utcnow
from ..hub import ALL, Hub
from .stream import active_expiries

log = logging.getLogger(__name__)
_PREV: dict[tuple, dict] = {}


def merge_ticks(hub: Hub, chain: OptionChain) -> OptionChain:
    """Overlay the newest ticks on the snapshot, only where a tick is newer than the quote it replaces."""
    newest = chain.ts
    for q in chain.quotes:
        t = hub.ticks.get(opt_key(chain.index, chain.expiry, q.strike, q.side))
        if t is None or (q.ts and t.recv_ts <= q.ts):
            continue
        q.ltp = t.ltp
        q.bid, q.ask = t.bid if t.bid is not None else q.bid, t.ask if t.ask is not None else q.ask
        q.volume = t.volume if t.volume is not None else q.volume
        q.oi = t.oi if t.oi is not None else q.oi
        q.ts = t.recv_ts
        newest = max(newest, t.recv_ts)
    chain.ts = newest
    s = hub.ticks.get(idx_key(chain.index))
    if s:
        chain.spot = s.ltp
    f, c = hub.ticks.get(fut_key(chain.index)), hub.near_future(chain.index)
    chain.future = f.ltp if f and c and c.expiry == chain.expiry else None
    return chain


async def _fill_previous_oi(hub: Hub, chain: OptionChain) -> None:
    """Providers that do not send yesterday's open interest get it from our own last snapshot of that day."""
    if any(q.prev_oi is not None for q in chain.quotes):
        return
    today = ist_day(utcnow())
    prev = hub.clock.previous_trading_day(today)
    rows = await hub.pool.fetch(
        """SELECT DISTINCT ON (strike, side) strike, side, oi, ltp FROM chain_rows
           WHERE index_code=$1 AND expiry=$2 AND ts >= $3::date AND ts < $4::date
           ORDER BY strike, side, ts DESC""",
        chain.index.value,
        chain.expiry,
        prev,
        today,
    )
    by = {(r["strike"], r["side"]): (r["oi"], r["ltp"]) for r in rows}
    if not by and chain.source == "kite":
        key = (chain.index, chain.expiry, prev)
        if key not in _PREV:
            near = [c for c in hub.option_contracts(chain.index, chain.expiry) if c.strike and abs(c.strike / chain.spot - 1) <= 0.025]
            try:
                _PREV[key] = await hub.providers["kite"].closing_oi(near, prev)
            except Exception as e:
                log.warning("previous open interest for %s %s: %s", chain.index, chain.expiry, e)
                _PREV[key] = {}
        by = _PREV[key]
    for q in chain.quotes:
        r = by.get((q.strike, q.side))
        if r:
            q.prev_oi = r[0]
            q.close = q.close or r[1]


async def resync(hub: Hub) -> None:
    while True:
        now = utcnow()
        live = hub.clock.is_fno_live(now)
        for code in ALL:
            for exp in active_expiries(hub, code):
                if not live and (code, exp) in hub.chains and hub.chains[(code, exp)].ts > now - timedelta(minutes=30):
                    continue
                try:
                    _name, chain = await hub.first("chain_order", "chain", code, exp, hub.option_contracts(code, exp))
                except Exception as e:
                    log.warning("chain %s %s: %s", code, exp, e)
                    continue
                if not chain.lot_size:
                    chain.lot_size = next((c.lot_size for c in hub.option_contracts(code, exp)), 0)
                await _fill_previous_oi(hub, chain)
                hub.chains[(code, exp)] = chain
                if live:
                    await _store(hub, chain)
        keep = {(c, e) for c in ALL for e in active_expiries(hub, c)}
        for k in [k for k in hub.chains if k not in keep]:
            del hub.chains[k]
        await asyncio.sleep(hub.settings.chain_resync_s if live else 300)


async def _store(hub: Hub, chain: OptionChain) -> None:
    ts = chain.ts.replace(second=0, microsecond=0)
    near = [q for q in chain.quotes if abs(q.strike / chain.spot - 1) <= 0.05]
    await hub.pool.executemany(
        """INSERT INTO chain_rows (ts,index_code,expiry,strike,side,ltp,bid,ask,volume,oi,prev_oi,iv,delta,gamma,theta,vega,source)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17) ON CONFLICT DO NOTHING""",
        [
            (ts, chain.index.value, chain.expiry, q.strike, q.side, q.ltp, q.bid, q.ask, q.volume, q.oi, q.prev_oi, q.iv,
             q.delta, q.gamma, q.theta, q.vega, chain.source)
            for q in near
        ],
    )


def chain_payload(hub: Hub, chain: OptionChain, view: Any, now: datetime) -> dict[str, Any]:
    vix = hub.ticks.get(VIX_KEY)
    rank = percentile_rank(hub.vix_history, vix.ltp) if vix else None
    rows = []
    for k in chain.strikes():
        if abs(k / chain.spot - 1) > 0.035:
            continue
        row: dict[str, Any] = {"strike": k}
        for side in ("CE", "PE"):
            q = chain.get(k, side)
            row[side.lower()] = None if q is None else {
                "ltp": q.ltp, "bid": q.bid, "ask": q.ask, "spread_pct": _r(q.spread_pct), "volume": q.volume, "oi": q.oi,
                "oi_change": q.oi_change, "iv": _r(q.iv, 1), "delta": _r(q.delta, 3), "gamma": _r(q.gamma, 5),
                "theta": _r(q.theta), "vega": _r(q.vega), "buildup": view.buildups.get(f"{k:g}", {}).get(side),
            }
        rows.append(row)
    return {
        "index": chain.index, "expiry": chain.expiry, "expiries": hub.expiries(chain.index)[:8], "spot": chain.spot,
        "future": chain.future, "lot_size": chain.lot_size, "source": chain.source, "updated_at": chain.ts,
        "age_s": round((now - chain.ts).total_seconds(), 1),
        "summary": {k: v for k, v in view_dict(view).items() if k != "buildups"},
        "iv_percentile": _r(rank, 0),
        "iv_percentile_basis": "India VIX, last 252 sessions" if rank is not None else None,
        "rows": rows,
    }


def _r(x: float | None, n: int = 2) -> float | None:
    return None if x is None else round(float(x), n)


async def analyse(hub: Hub) -> None:
    """Recompute the chain read every two seconds in market hours and publish it."""
    last_saved: dict[tuple[IndexCode, date], datetime] = {}
    while True:
        now = utcnow()
        live = hub.clock.is_fno_live(now)
        for code in ALL:
            for i, exp in enumerate(active_expiries(hub, code)):
                chain = hub.chains.get((code, exp))
                if chain is None or not chain.quotes:
                    continue
                merge_ticks(hub, chain)
                view = analyse_chain(chain, hub.risk_free)
                if i == 0:
                    hub.views[code] = view
                payload = chain_payload(hub, chain, view, now)
                await hub.bus.set_state(f"chain:{code}:{exp}", payload)
                if i == 0:
                    await hub.bus.set_state(f"chain:{code}", payload)
                if live:
                    await hub.bus.publish(f"chain:{code}:{exp}", payload)
                key = (code, exp)
                if live and now - last_saved.get(key, now - timedelta(hours=1)) >= timedelta(minutes=1):
                    last_saved[key] = now
                    await hub.pool.execute(
                        """INSERT INTO chain_summary (ts,index_code,expiry,spot,future,atm_strike,atm_iv,pcr_oi,pcr_volume,max_pain,
                           call_wall,put_wall,score) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13) ON CONFLICT DO NOTHING""",
                        now.replace(second=0, microsecond=0), code.value, exp, chain.spot, chain.future, view.atm, view.atm_iv,
                        view.pcr_oi, view.pcr_volume, view.max_pain, view.call_wall, view.put_wall, view.score,
                    )
        await asyncio.sleep(2 if live else 30)
