"""Every model's own calls, played out on paper with the same rules, so models can be compared on your market.

When any model (scout, decider or an extra one you add) gives a plan that passes the checks, a shadow trade follows it:
entry only if the index reaches the entry range in time and the offer is within the limit, two lots, half booked at
target 1 with the stop moved to entry, stop checked against the bid, square-off at 15:05. No model manages its shadow
trade after entry, so the comparison is of the calls themselves.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any

import asyncpg

from ..clock import ist_day
from ..domain import IST, Tick, utcnow
from ..signals.trade import PaperTrade

log = logging.getLogger(__name__)
SQUARE_OFF = time(15, 5)


@dataclass(slots=True)
class Shadow:
    model: str
    role: str
    decision_id: int
    index: str
    action: str
    key: str
    plan: dict[str, Any]
    prem: dict[str, Any]
    lot: int
    exchange: str
    symbol: str
    strike: float
    expiry: Any
    created: datetime
    valid_until: datetime
    max_hold: int
    trade: PaperTrade | None = None
    row_id: int | None = None


class ShadowBook:
    def __init__(self, pool: asyncpg.Pool, quote: Any, spot: Any, closes5: Any):
        self.pool, self.quote, self.spot, self.closes5 = pool, quote, spot, closes5
        self.items: list[Shadow] = []
        self.watch: set[str] = set()
        self.dirty = False

    def add(self, s: Shadow) -> None:
        if any(x.model == s.model and x.index == s.index and (x.trade is None or x.trade.closed is None) for x in self.items):
            return  # one shadow trade per model and index at a time, like the desk
        self.items.append(s)
        self.watch.add(s.key)

    def on_tick(self, t: Tick) -> None:
        if t.key in self.watch:
            self.dirty = True

    async def step(self, now: datetime) -> None:
        local = now.astimezone(IST)
        done: list[Shadow] = []
        for s in self.items:
            q = self.quote(s.key)
            if s.trade is None:
                if now > s.valid_until or local.time() >= SQUARE_OFF:
                    done.append(s)
                    continue
                spot = self.spot(s.index)
                lo, hi = min(s.plan["entry_low"], s.plan["entry_high"]), max(s.plan["entry_low"], s.plan["entry_high"])
                tol = (spot or 0) * 0.0005
                if q and q.ask and spot and lo - tol <= spot <= hi + tol and q.ask <= s.prem["entry_limit"]:
                    s.trade = PaperTrade(q.ask, s.prem["stop"], s.prem["target1"], s.prem["target2"], s.lot, s.exchange, now)
                    await self._open(s)
                continue
            tr = s.trade
            if tr.closed is None and q and q.bid:
                tr.on_tick(now, q.bid, q.bid)
            if tr.closed is None:
                c5 = self.closes5(s.index)
                d = 1 if s.action == "BUY_CE" else -1
                mark = (q.bid if q and q.bid else tr.entry)
                if local.time() >= SQUARE_OFF:
                    tr.close(now, mark, "SQUARE_OFF")
                elif now - tr.opened >= timedelta(minutes=s.max_hold):
                    tr.close(now, mark, "TIME_STOP")
                elif c5 is not None and d * (c5 - s.plan["stop"]) < 0:
                    tr.close(now, mark, "INDEX_STOP")
            if tr.closed is not None:
                await self._close(s)
                done.append(s)
        for s in done:
            self.items.remove(s)
        self.watch = {s.key for s in self.items}
        self.dirty = False

    async def _open(self, s: Shadow) -> None:
        tr = s.trade
        assert tr is not None
        s.row_id = await self.pool.fetchval(
            """INSERT INTO trades (mode, origin, model, index_code, action, exchange, symbol, contract_key, strike, expiry, lot_size, lots,
                 scout_decision, confidence, entry_limit, stop_loss, target1, target2, index_entry, index_stop, index_target1, index_target2,
                 risk_reward, max_hold_min, plan, state, valid_until, filled_qty, open_qty, entry_price, entered_at, stop_now, created_at)
               VALUES ('PAPER','shadow',$1,$2,$3,$4,$5,'',$6,$7,$8,2,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21,'OPEN',$22,$23,$23,$24,$25,$12,$25)
               RETURNING id""",
            s.model, s.index, s.action, s.exchange, s.symbol, s.strike, s.expiry, s.lot, s.decision_id, float(s.plan["confidence"]),
            s.prem["entry_limit"], s.prem["stop"], s.prem["target1"], s.prem["target2"], (s.plan["entry_low"] + s.plan["entry_high"]) / 2,
            s.plan["stop"], s.plan["target1"], s.plan["target2"], s.prem["risk_reward"], s.max_hold,
            {"thesis": s.plan["thesis"], "plan": s.plan, "premiums": s.prem, "key": s.key, "role": s.role},
            s.valid_until, 2 * s.lot, tr.entry, tr.opened,
        )

    async def _close(self, s: Shadow) -> None:
        tr = s.trade
        if tr is None or s.row_id is None or tr.closed is None:
            return
        r = tr.result(ist_day(tr.closed))
        await self.pool.execute(
            """UPDATE trades SET state='CLOSED', open_qty=0, exit_value=$2, exited_at=$3, exit_reason=$4, gross_pnl=$5, charges=$6, net_pnl=$7,
               high_price=$8, low_price=$9, t1_done=$10 WHERE id=$1""",
            s.row_id, sum(k * s.lot * p for k, p in tr.exits), tr.closed, tr.reason, round(r["gross"], 2), round(r["charges"], 2),
            round(r["net"], 2), tr.high, tr.low, any(e.kind == "T1" for e in tr.events),
        )

    async def expire_all(self) -> None:
        """At startup: shadow trades left open by a restart are closed at their last known value."""
        await self.pool.execute(
            "UPDATE trades SET state='CANCELLED', note='server restarted' WHERE origin='shadow' AND state IN ('OPEN','PROPOSED','ENTERING')"
        )


SCOREBOARD_SQL = """
WITH t AS (
  SELECT model, origin, index_code, net_pnl, filled_qty, lot_size, entered_at, exited_at, exit_reason,
         ((exit_value / NULLIF(filled_qty, 0)) - entry_price - COALESCE((plan->'premiums'->>'cost')::float, 0))
         / NULLIF(entry_price - stop_loss + COALESCE((plan->'premiums'->>'cost')::float, 0), 0) AS r
  FROM trades WHERE state='CLOSED' AND entry_price IS NOT NULL AND created_at >= $1
)
SELECT model, origin, count(*) AS trades, count(*) FILTER (WHERE r > 0) AS wins, avg(r) AS avg_r, sum(r) AS total_r,
       sum(net_pnl / NULLIF(filled_qty, 0) * lot_size) AS net_per_lot, avg(EXTRACT(EPOCH FROM exited_at - entered_at) / 60)::float AS avg_minutes,
       min(r) AS worst_r, max(r) AS best_r
FROM t GROUP BY model, origin ORDER BY origin, total_r DESC NULLS LAST
"""

CALLS_SQL = """
SELECT model, count(*) AS calls, count(*) FILTER (WHERE NOT ok) AS failures, (avg(latency_ms) FILTER (WHERE ok))::float AS avg_latency_ms,
       sum(cost_usd) AS cost_usd, sum(cost_usd) FILTER (WHERE ts >= $2) AS cost_today_usd
FROM model_calls WHERE ts >= $1 GROUP BY model
"""

DECISIONS_SQL = """
SELECT model, count(*) AS decisions, count(*) FILTER (WHERE action <> 'NO_TRADE') AS trade_calls, count(*) FILTER (WHERE valid) AS valid_plans
FROM decisions WHERE ts >= $1 GROUP BY model
"""


async def scoreboard(pool: asyncpg.Pool, days: int = 30) -> list[dict[str, Any]]:
    since = utcnow() - timedelta(days=days)
    today = datetime.combine(ist_day(utcnow()), time(0), IST)
    calls = {r["model"]: dict(r) for r in await pool.fetch(CALLS_SQL, since, today)}
    decs = {r["model"]: dict(r) for r in await pool.fetch(DECISIONS_SQL, since)}
    out: dict[str, dict[str, Any]] = {}
    for r in await pool.fetch(SCOREBOARD_SQL, since):
        m = out.setdefault(r["model"], {"model": r["model"]})
        key = "desk" if r["origin"] == "desk" else "shadow"
        m[key] = {k: (round(float(v), 3) if isinstance(v, float) else v) for k, v in dict(r).items() if k not in ("model", "origin")}
    for name in set(calls) | set(decs) | set(out):
        m = out.setdefault(name, {"model": name})
        c, d = calls.get(name, {}), decs.get(name, {})
        m["calls"] = c.get("calls", 0)
        m["failures"] = c.get("failures", 0)
        m["avg_latency_ms"] = round(c["avg_latency_ms"]) if c.get("avg_latency_ms") else None
        m["cost_usd"] = round(c.get("cost_usd") or 0, 4)
        m["cost_today_usd"] = round(c.get("cost_today_usd") or 0, 4)
        m["decisions"] = d.get("decisions", 0)
        m["trade_calls"] = d.get("trade_calls", 0)
        m["valid_plans"] = d.get("valid_plans", 0)
    return sorted(out.values(), key=lambda m: -(m.get("shadow", {}).get("total_r") or -99))
