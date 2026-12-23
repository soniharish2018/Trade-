"""The trading desk: one trade at a time, from proposal to close, with paper and live using the same code.

Rules this file keeps, whatever happens:
- An order row (with a unique tag) is written before the broker is asked. After a timeout the order book is searched
  for that tag, so an order is never sent twice.
- While a position is open, a stop-loss order rests at the exchange for every unit held.
- Working sell orders never add up to more than the units held, so the app cannot leave you short an option.
- Profit is booked by shrinking the stop order first and then selling, and an exit converts the stop order itself.
- The broker's own position is checked every few seconds; a sale made outside the app is taken into account.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

import asyncpg

from ..alerts.push import Alerts
from ..bus import Bus
from ..clock import MarketClock, ist_day
from ..domain import IST, Tick, utcnow
from ..signals.charges import charges
from .broker import Broker, NewOrder, OrderRejected, OrderState, OrderUnknown, PaperBroker, tick_down, tick_up
from .limits import DayRecord, TradingConfig, blocked, size

log = logging.getLogger(__name__)
ACTIVE = ("PROPOSED", "ENTERING", "OPEN", "EXITING")
WORKING = ("SENT", "PENDING", "OPEN", "TRIGGER_PENDING", "UNKNOWN", "NEW")
SQUARE_OFF = time(15, 5)
ESCALATE_S = 4.0  # an exit or triggered stop that has not filled by then goes to market


@dataclass(slots=True)
class Order:
    id: int
    purpose: str
    tag: str
    side: str
    order_type: str
    qty: int
    price: float | None
    trigger: float | None
    broker_id: str | None = None
    status: str = "NEW"
    filled: int = 0
    avg: float | None = None
    modifications: int = 0
    message: str = ""
    sent_at: datetime | None = None
    changed_at: datetime | None = None
    triggered_at: datetime | None = None

    @property
    def working(self) -> bool:
        return self.status in WORKING

    @property
    def unfilled(self) -> int:
        return max(0, self.qty - self.filled) if self.working else 0


@dataclass(slots=True)
class Trade:
    row: dict[str, Any]
    key: str  # live-price key of the option
    orders: list[Order] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    checked_position_at: datetime | None = None
    manage_note: str = ""

    def __getattr__(self, k: str) -> Any:
        try:
            return self.row[k]
        except KeyError as e:
            raise AttributeError(k) from e

    def latest(self, purpose: str) -> Order | None:
        xs = [o for o in self.orders if o.purpose == purpose]
        return xs[-1] if xs else None

    def working_sells(self) -> list[Order]:
        return [o for o in self.orders if o.side == "SELL" and o.working]


class Desk:
    def __init__(self, pool: asyncpg.Pool, bus: Bus, clock: MarketClock, alerts: Alerts, quote: Any, spot: Any,
                 live: Broker | None, closes5: Any):
        self.pool, self.bus, self.clock, self.alerts = pool, bus, clock, alerts
        self.quote = quote  # key -> Tick | None
        self.spot = spot  # index code -> float | None
        self.closes5 = closes5  # index code -> last finished 5-minute close
        self.paper = PaperBroker(quote)
        self.live = live
        self.broker_name = "Zerodha"  # set by the engine: Zerodha or Upstox
        self.cfg = TradingConfig()
        self.trades: dict[int, Trade] = {}
        self.wake = asyncio.Event()
        self.watch: set[str] = set()
        self._book: dict[str, OrderState] = {}
        self._book_at = datetime.min.replace(tzinfo=IST)
        self._seq = 0

    # ---------- plumbing ----------

    def broker(self, t: Trade) -> Broker:
        if t.mode == "LIVE":
            if self.live is None:
                raise OrderRejected("live trading is not configured", "auth")
            return self.live
        return self.paper

    def on_tick(self, tk: Tick) -> None:
        if tk.key in self.watch:
            self.paper.on_tick(tk)
            self.wake.set()

    def on_order_update(self, _data: dict[str, Any]) -> None:
        self._book_at = datetime.min.replace(tzinfo=IST)  # force a fresh read
        self.wake.set()

    async def _save(self, t: Trade, **kw: Any) -> None:
        t.row.update(kw)
        cols = ", ".join(f"{k}=${i + 2}" for i, k in enumerate(kw))
        await self.pool.execute(f"UPDATE trades SET {cols} WHERE id=$1", t.id, *kw.values())
        await self.bus.publish("trade", self.view(t))

    async def _event(self, t: Trade, kind: str, detail: str = "", data: dict[str, Any] | None = None) -> None:
        await self.pool.execute("INSERT INTO trade_events (trade_id, kind, detail, data, ts) VALUES ($1,$2,$3,$4,$5)", t.id, kind, detail, data or {}, utcnow())
        log.info("trade %s %s: %s", t.id, kind, detail)

    async def _new_order(self, t: Trade, purpose: str, side: str, order_type: str, qty: int, price: float | None, trigger: float | None) -> Order:
        self._seq += 1
        tag = f"id{t.id}{purpose[0]}{len(t.orders) + 1}x{self._seq % 100}"[:20]
        oid = await self.pool.fetchval(
            """INSERT INTO orders (trade_id, purpose, tag, side, order_type, qty, price, trigger_price, status)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,'NEW') RETURNING id""",
            t.id, purpose, tag, side, order_type, qty, price, trigger,
        )
        o = Order(oid, purpose, tag, side, order_type, qty, price, trigger)
        t.orders.append(o)
        return o

    async def _save_order(self, o: Order) -> None:
        await self.pool.execute(
            """UPDATE orders SET broker_id=$2, status=$3, filled_qty=$4, avg_price=$5, order_type=$6, qty=$7, price=$8, trigger_price=$9,
               modifications=$10, message=$11, updated_at=now() WHERE id=$1""",
            o.id, o.broker_id, o.status, o.filled, o.avg, o.order_type, o.qty, o.price, o.trigger, o.modifications, o.message[:300],
        )

    async def _place(self, t: Trade, o: Order) -> bool:
        b = self.broker(t)
        exchange, symbol = t.exchange, t.symbol
        req = NewOrder(exchange, symbol, t.key, o.side, o.qty, o.order_type, o.tag, o.price, o.trigger, t.row.get("contract_key") or "")
        o.sent_at = o.changed_at = utcnow()
        try:
            o.broker_id = await b.place(req)
            o.status = "SENT"
        except OrderRejected as e:
            o.status, o.message = "REJECTED", str(e)
            await self._save_order(o)
            await self._event(t, "ORDER_REJECTED", f"{o.purpose} {o.side} {o.qty}: {e}")
            name = self.broker_name
            where = "the Kite developer console" if name == "Zerodha" else "your Upstox app's static IP settings"
            hint = {"ip": f" The server's IP address must be registered in {where}.",
                    "auth": f" Log in to {name} again from the app.", "margin": f" Not enough funds in the {name} account."}.get(e.kind, "")
            await self.alerts.send("RISK", f"{name} refused the {o.purpose.lower()} order", f"{t.symbol}: {e}.{hint}", index=t.index_code,
                                   data={"trade_id": t.id}, dedupe=f"reject:{o.tag}")
            return False
        except OrderUnknown as e:
            o.status, o.message = "UNKNOWN", str(e)
            await self._save_order(o)
            await self._event(t, "ORDER_UNCONFIRMED", f"{o.purpose}: {e}; checking the order book")
            await self._resolve_unknown(t, o)
            return o.broker_id is not None
        await self._save_order(o)
        await self._refresh_one(t, o)  # learn at once whether it was accepted, triggered or filled
        return True

    async def _resolve_unknown(self, t: Trade, o: Order) -> None:
        b = self.broker(t)
        for wait in (0.5, 1.5, 3.0):
            await asyncio.sleep(wait)
            try:
                st = await b.find(o.tag)
            except (OrderUnknown, OrderRejected):
                continue
            if st is not None:
                o.broker_id = st.broker_id
                self._apply(o, st)
                await self._save_order(o)
                await self._event(t, "ORDER_FOUND", f"{o.purpose} order {st.broker_id} found by its tag")
                return
            if wait == 3.0:
                break
        if o.sent_at and utcnow() - o.sent_at > timedelta(seconds=30):
            o.status, o.message = "REJECTED", "never reached the order book"
            await self._save_order(o)

    def _apply(self, o: Order, st: OrderState) -> None:
        # A stop-loss order shows OPEN only after its trigger price was hit.
        if st.status == "OPEN" and o.order_type == "SL" and o.triggered_at is None:
            o.triggered_at = utcnow()
        o.status = st.status if st.status != "PENDING" or o.status in ("NEW", "SENT", "UNKNOWN") else o.status
        o.filled, o.avg = max(o.filled, st.filled), st.avg_price or o.avg

    async def _modify(self, t: Trade, o: Order, *, order_type: str, qty: int, price: float | None = None, trigger: float | None = None) -> bool:
        if o.broker_id is None:
            return False
        if o.modifications >= 20:  # Zerodha caps modifications per order
            return await self._replace(t, o, order_type, qty, price, trigger)
        try:
            await self.broker(t).modify(o.broker_id, order_type=order_type, qty=qty, price=price, trigger=trigger)
        except OrderRejected as e:
            await self._refresh_one(t, o)
            if o.working:
                await self._event(t, "MODIFY_REFUSED", f"{o.purpose}: {e}")
            return False
        except OrderUnknown:
            await self._refresh_one(t, o)
            return False
        o.order_type, o.qty, o.modifications, o.changed_at = order_type, qty, o.modifications + 1, utcnow()
        if price is not None:
            o.price = price
        if trigger is not None:
            o.trigger = trigger
        if order_type != "SL":
            o.triggered_at = None
        await self._save_order(o)
        self._book_at = datetime.min.replace(tzinfo=IST)
        return True

    async def _replace(self, t: Trade, o: Order, order_type: str, qty: int, price: float | None, trigger: float | None) -> bool:
        if not await self._cancel(t, o):
            return False
        await self._account(t)
        n = await self._new_order(t, o.purpose, o.side, order_type, min(qty, t.open_qty), price, trigger)
        return await self._place(t, n)

    async def _cancel(self, t: Trade, o: Order) -> bool:
        if not o.working or o.broker_id is None:
            return not o.working
        try:
            await self.broker(t).cancel(o.broker_id)
        except (OrderRejected, OrderUnknown) as e:
            log.info("cancel %s: %s", o.tag, e)
        for _ in range(6):
            await self._refresh_one(t, o)
            if not o.working:
                return True
            await asyncio.sleep(0.4)
        return False

    async def _refresh_one(self, t: Trade, o: Order) -> None:
        if o.broker_id is None:
            if o.status == "UNKNOWN":
                await self._resolve_unknown(t, o)
            return
        try:
            st = await self.broker(t).order(o.broker_id)
        except (OrderUnknown, OrderRejected) as e:
            if t.mode == "PAPER":
                o.status, o.message = "CANCELLED", str(e)
            return
        self._apply(o, st)
        await self._save_order(o)

    async def _refresh(self, t: Trade) -> None:
        for o in t.orders:
            if o.working:
                await self._refresh_one(t, o)
        await self._account(t)

    async def _account(self, t: Trade) -> None:
        """Positions from fills. Entry fills add units; every sell fill removes them and adds to the exit value."""
        bought = sum(o.filled for o in t.orders if o.side == "BUY")
        cost = sum(o.filled * (o.avg or 0) for o in t.orders if o.side == "BUY")
        sold = sum(o.filled for o in t.orders if o.side == "SELL")
        value = sum(o.filled * (o.avg or 0) for o in t.orders if o.side == "SELL") + float(t.row.get("_outside_value", 0.0))
        sold += int(t.row.get("_outside_qty", 0))
        changed: dict[str, Any] = {}
        if bought != t.filled_qty:
            changed["filled_qty"] = bought
        if bought and (t.entry_price is None or abs(t.entry_price - cost / bought) > 1e-9):
            changed["entry_price"] = round(cost / bought, 4)
        if bought - sold != t.open_qty:
            changed["open_qty"] = max(0, bought - sold)
        if abs(value - (t.exit_value or 0)) > 1e-9:
            changed["exit_value"] = round(value, 4)
        if changed:
            await self._save(t, **changed)

    # ---------- proposals ----------

    async def day(self, mode: str) -> DayRecord:
        start = datetime.combine(ist_day(utcnow()), time(0), IST)
        rows = await self.pool.fetch(
            """SELECT state, net_pnl, index_code FROM trades WHERE origin='desk' AND mode=$1 AND created_at >= $2
               AND state NOT IN ('PROPOSED','CANCELLED','EXPIRED','REJECTED') ORDER BY created_at""",
            mode, start,
        )
        rec = DayRecord(opened=len(rows))
        for r in rows:
            if r["state"] == "CLOSED":
                rec.realised += r["net_pnl"] or 0
                rec.losses_in_a_row = rec.losses_in_a_row + 1 if (r["net_pnl"] or 0) < 0 else 0
        act = [t for t in self.trades.values() if t.origin == "desk" and t.mode == mode and t.state in ("ENTERING", "OPEN", "EXITING")]
        rec.active = len(act)
        rec.active_indices = frozenset(t.index_code for t in act)
        rec.unrealised = sum(self.unrealised(t) for t in act)
        return rec

    def unrealised(self, t: Trade) -> float:
        q = self.quote(t.key)
        if not t.filled_qty or q is None:
            return 0.0
        mark = q.bid or q.ltp
        return (t.exit_value or 0) + mark * t.open_qty - (t.entry_price or 0) * t.filled_qty

    async def propose(self, *, index: str, model: str, scout_id: int | None, decider_id: int | None, plan: dict[str, Any],
                      prem: dict[str, Any], lot_size: int, expiry: Any, symbol: str, exchange: str, contract_key: str, key: str,
                      confidence: float, valid_minutes: int, max_hold: int, index_levels: dict[str, float]) -> Trade | str:
        """Create a trade from an agreed plan, or say why not."""
        cfg = self.cfg
        mode = "LIVE" if cfg.live else "PAPER"
        if any(t.state == "PROPOSED" for t in self.trades.values() if t.origin == "desk"):
            return "Another trade is waiting for approval"
        rec = await self.day(mode)
        why = blocked(cfg, rec, index)
        if why:
            return why
        if confidence < cfg.min_confidence:
            return f"Confidence {confidence:.0f} is below your minimum {cfg.min_confidence:.0f}"
        risk_lot = prem["risk_per_unit"] * lot_size + (prem["entry_limit"] - prem["entry_ref"]) * lot_size
        funds = await (self.live.funds() if mode == "LIVE" and self.live else self.paper.funds())
        lots, why = size(cfg, rec, risk_lot, prem["entry_limit"] * lot_size, funds)
        if why:
            return why
        now = utcnow()
        so = datetime.combine(now.astimezone(IST).date(), SQUARE_OFF, IST)
        max_hold = min(max_hold, int((so - now).total_seconds() // 60))
        if max_hold < 10:
            return "Too close to the 15:05 square-off"
        state = "PROPOSED" if cfg.mode == "APPROVE" else "ENTERING"
        row = await self.pool.fetchrow(
            """INSERT INTO trades (mode, origin, model, index_code, action, exchange, symbol, contract_key, strike, expiry, lot_size, lots,
                 scout_decision, decider_decision, confidence, entry_limit, stop_loss, target1, target2, index_entry, index_stop, index_target1,
                 index_target2, risk_reward, max_hold_min, plan, state, expires_at, valid_until, stop_now, created_at)
               VALUES ($1,'desk',$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21,$22,$23,$24,$25,$26,$27,$28,$16,$29)
               RETURNING *""",
            mode, model, index, plan["action"], exchange, symbol, contract_key, prem["strike"], expiry, lot_size, lots, scout_id, decider_id,
            confidence, prem["entry_limit"], prem["stop"], prem["target1"], prem["target2"], index_levels["entry"], index_levels["stop"],
            index_levels["target1"], index_levels["target2"], prem["risk_reward"], max_hold, {"thesis": plan["thesis"], "plan": plan, "premiums": prem, "key": key,
                                                                                            "entry_low": plan["entry_low"], "entry_high": plan["entry_high"]},
            state, now + timedelta(seconds=cfg.approval_seconds) if state == "PROPOSED" else None, now + timedelta(minutes=valid_minutes), now,
        )
        t = Trade(dict(row), key)
        self.trades[t.id] = t
        self.watch.add(key)
        side = "call" if plan["action"] == "BUY_CE" else "put"
        await self._event(t, state, f"{lots} lot(s) of {symbol}, limit {prem['entry_limit']:.2f}, stop {prem['stop']:.2f}, targets {prem['target1']:.2f}/{prem['target2']:.2f}")
        if state == "PROPOSED":
            await self.alerts.send("APPROVAL", f"Approve {index} {side}? ({cfg.approval_seconds}s)",
                                   f"Buy {lots} lot(s) {symbol} up to ₹{prem['entry_limit']:.2f}. Stop ₹{prem['stop']:.2f}, targets ₹{prem['target1']:.2f} / ₹{prem['target2']:.2f}. "
                                   f"Max loss about ₹{risk_lot * lots:,.0f}.", index=index, data={"trade_id": t.id}, dedupe=f"approve:{t.id}")
        await self.bus.publish("trade", self.view(t))
        self.wake.set()
        return t

    async def approve(self, trade_id: int) -> str | None:
        t = self.trades.get(trade_id)
        if t is None or t.state != "PROPOSED":
            return "This trade is no longer waiting for approval"
        async with t.lock:
            if t.expires_at and utcnow() > t.expires_at:
                await self._save(t, state="EXPIRED", note="Approval came too late")
                return "Approval came too late"
            why = blocked(self.cfg, await self.day(t.mode), t.index_code)
            if why:
                await self._save(t, state="CANCELLED", note=why)
                return why
            await self._save(t, state="ENTERING", expires_at=None)
            await self._event(t, "APPROVED", "Approved in the app")
        self.wake.set()
        return None

    async def reject(self, trade_id: int) -> str | None:
        t = self.trades.get(trade_id)
        if t is None or t.state != "PROPOSED":
            return "This trade is no longer waiting for approval"
        await self._save(t, state="CANCELLED", note="Rejected in the app")
        await self._event(t, "REJECTED", "Rejected in the app")
        return None

    async def request_exit(self, trade_id: int, reason: str = "MANUAL") -> str | None:
        t = self.trades.get(trade_id)
        if t is None or t.state not in ("ENTERING", "OPEN", "PROPOSED"):
            return "Nothing to exit"
        async with t.lock:
            await self._exit(t, reason)
        return None

    async def kill(self) -> int:
        """Switch trading off and close every desk position now."""
        self.cfg = TradingConfig.from_dict(self.cfg.as_dict() | {"mode": "OFF"})
        n = 0
        for t in list(self.trades.values()):
            if t.origin == "desk" and t.state in ACTIVE:
                async with t.lock:
                    await self._exit(t, "KILL_SWITCH")
                n += 1
        await self.alerts.send("RISK", "Kill switch used", f"Trading is off. {n} trade(s) are being closed.", dedupe=f"kill:{utcnow():%H%M%S}")
        return n

    # ---------- the loop ----------

    async def run(self) -> None:
        await self.restore()
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=1.0)
            except TimeoutError:
                pass
            self.wake.clear()
            try:
                await self.step_all()
            except Exception:
                log.exception("desk step failed")
                await asyncio.sleep(1)

    async def step_all(self) -> None:
        now = utcnow()
        for mode in ("PAPER", "LIVE"):
            if self.cfg.max_daily_loss and any(t.mode == mode and t.state in ("OPEN", "ENTERING") for t in self.trades.values()):
                rec = await self.day(mode)
                if rec.total <= -self.cfg.max_daily_loss:
                    for t in [t for t in self.trades.values() if t.mode == mode and t.state in ("OPEN", "ENTERING")]:
                        async with t.lock:
                            await self._exit(t, "DAILY_LOSS_LIMIT")
                    await self.alerts.send("RISK", "Daily loss limit reached", f"₹{-rec.total:,.0f} lost today in {mode.lower()} mode. "
                                           "Open trades are being closed and no new trades will be taken today.", dedupe=f"dll:{mode}:{ist_day(now)}")
        for t in list(self.trades.values()):
            if t.state not in ACTIVE:
                self._drop(t)
                continue
            async with t.lock:
                try:
                    await self.step(t, now)
                except (OrderRejected, OrderUnknown) as e:
                    log.warning("trade %s: %s", t.id, e)

    def _drop(self, t: Trade) -> None:
        self.trades.pop(t.id, None)
        if not any(x.key == t.key for x in self.trades.values()):
            self.watch.discard(t.key)

    async def step(self, t: Trade, now: datetime) -> None:
        if t.state == "PROPOSED":
            if t.expires_at and now > t.expires_at:
                await self._save(t, state="EXPIRED", note="Not approved in time")
                await self._event(t, "EXPIRED", "Not approved in time")
            return
        await self._refresh(t)
        q = self.quote(t.key)
        if q:
            hi = max(t.high_price or q.ltp, q.ltp) if t.state != "ENTERING" else None
            lo = min(t.low_price or q.ltp, q.ltp) if t.state != "ENTERING" else None
            if hi is not None and (hi != t.high_price or lo != t.low_price):
                t.row["high_price"], t.row["low_price"] = hi, lo
        if t.state == "ENTERING":
            await self._entering(t, now, q)
        elif t.state == "OPEN":
            await self._open(t, now, q)
        elif t.state == "EXITING":
            await self._exiting(t, now, q)

    # ---------- entering ----------

    async def _entering(self, t: Trade, now: datetime, q: Tick | None) -> None:
        o = t.latest("ENTRY")
        lo, hi = t.plan["entry_low"], t.plan["entry_high"]
        spot = self.spot(t.index_code)
        tol = (spot or 0) * 0.0005
        in_range = spot is not None and lo - tol <= spot <= hi + tol
        if o is None:
            if now > t.valid_until:
                await self._finish_entry(t, "Entry window passed before the price was right")
                return
            if not self.clock.is_index_live(now) or q is None or not q.ask or not in_range or q.ask > t.entry_limit:
                return
            o = await self._new_order(t, "ENTRY", "BUY", "LIMIT", t.lots * t.lot_size, min(tick_up(q.ask), t.entry_limit), None)
            if await self._place(t, o):
                await self._event(t, "ENTRY_SENT", f"Buy {o.qty} at up to {o.price:.2f}")
                await self._account(t)
            elif o.status == "REJECTED":
                await self._finish_entry(t, f"Entry refused: {o.message}", rejected=True)
            return
        if o.status == "COMPLETE":
            await self._entered(t, now)
        elif not o.working:
            if t.filled_qty:
                await self._entered(t, now)
            else:
                await self._finish_entry(t, f"Entry {o.status.lower()}: {o.message}" if o.status == "REJECTED" else "Entry not filled",
                                         rejected=o.status == "REJECTED")
        else:
            gone = now > t.valid_until or (spot is not None and not (lo - 4 * tol <= spot <= hi + 4 * tol))
            if gone:
                await self._event(t, "ENTRY_CANCEL", "Entry window passed" if now > t.valid_until else "Index left the entry range")
                await self._cancel(t, o)
                await self._account(t)
                if not o.working:
                    if t.filled_qty:
                        await self._entered(t, now)
                    else:
                        await self._finish_entry(t, "Price moved away before the order filled")
            elif q and q.ask and o.price is not None and o.price < q.ask <= t.entry_limit and o.changed_at and now - o.changed_at > timedelta(seconds=5) \
                    and o.modifications < 10:
                await self._modify(t, o, order_type="LIMIT", qty=o.qty, price=min(tick_up(q.ask), t.entry_limit))

    async def _finish_entry(self, t: Trade, why: str, rejected: bool = False) -> None:
        await self._save(t, state="REJECTED" if rejected else "EXPIRED", note=why)
        await self._event(t, "NOT_ENTERED", why)

    async def _entered(self, t: Trade, now: datetime) -> None:
        await self._account(t)
        await self._save(t, state="OPEN", entered_at=now, stop_now=t.stop_loss, high_price=t.entry_price, low_price=t.entry_price)
        await self._event(t, "FILLED", f"Bought {t.filled_qty} at {t.entry_price:.2f}")
        await self._ensure_stop(t)
        await self.alerts.send("TRADE", f"{t.index_code}: bought {t.symbol}", f"{t.filled_qty} units at ₹{t.entry_price:.2f}. Stop-loss ₹{t.stop_now:.2f} "
                               f"placed{f' at {self.broker_name}' if t.mode == 'LIVE' else ' (paper)'}; targets ₹{t.target1:.2f} / ₹{t.target2:.2f}.",
                               index=t.index_code, data={"trade_id": t.id}, dedupe=f"filled:{t.id}")

    # ---------- open ----------

    @staticmethod
    def _stop_limit(trigger: float) -> float:
        return tick_down(max(0.05, trigger - max(0.5, 0.05 * trigger)))

    async def _ensure_stop(self, t: Trade) -> None:
        """A stop order must cover every unit that is not already being sold."""
        await self._account(t)
        cover = t.open_qty - sum(o.unfilled for o in t.working_sells() if o.purpose != "STOP")
        stop = next((o for o in t.working_sells() if o.purpose == "STOP"), None)
        if cover <= 0:
            if stop:
                await self._cancel(t, stop)
            return
        if stop is None:
            trig = t.stop_now
            q = self.quote(t.key)
            if q and q.ltp <= trig:  # already through the stop: sell now
                o = await self._new_order(t, "EXIT", "SELL", "LIMIT", cover, tick_down(q.bid or q.ltp), None)
                await self._place(t, o)
                await self._save(t, state="EXITING", exit_reason=t.exit_reason or ("BREAKEVEN" if t.t1_done else "STOP"))
                return
            o = await self._new_order(t, "STOP", "SELL", "SL", cover, self._stop_limit(trig), trig)
            if await self._place(t, o):
                await self._event(t, "STOP_PLACED", f"Stop-loss for {cover} at {trig:.2f}")
            else:
                await self.alerts.send("RISK", f"{t.index_code}: stop-loss could not be placed", "The app will keep trying and will sell at market if the "
                                       "price reaches the stop.", index=t.index_code, data={"trade_id": t.id}, dedupe=f"nostop:{t.id}", within=timedelta(minutes=5))
        elif stop.qty - stop.filled != cover and stop.filled == 0:
            await self._modify(t, stop, order_type=stop.order_type, qty=cover, price=stop.price, trigger=stop.trigger)

    async def _open(self, t: Trade, now: datetime, q: Tick | None) -> None:
        await self._check_position(t, now)
        if t.state != "OPEN":
            return
        if t.open_qty <= 0:
            await self._close(t, now)
            return
        stop = next((o for o in t.working_sells() if o.purpose == "STOP"), None)
        if stop is None:
            await self._ensure_stop(t)
            stop = next((o for o in t.working_sells() if o.purpose == "STOP"), None)
        # A triggered stop that has not filled goes to market.
        if stop and stop.status == "OPEN" and stop.order_type == "SL" and stop.triggered_at and now - stop.triggered_at > timedelta(seconds=ESCALATE_S):
            await self._modify(t, stop, order_type="MARKET", qty=stop.qty)
            await self._save(t, state="EXITING", exit_reason=t.exit_reason or ("BREAKEVEN" if t.t1_done else "STOP"))
            return
        book = next((o for o in t.working_sells() if o.purpose == "BOOK"), None)
        if book and book.order_type == "LIMIT" and book.changed_at and now - book.changed_at > timedelta(seconds=ESCALATE_S):
            await self._modify(t, book, order_type="MARKET", qty=book.qty)
        if stop and stop.filled and not stop.working:
            await self._account(t)
            if t.open_qty <= 0:
                await self._close(t, now, reason="BREAKEVEN" if t.t1_done else "STOP")
            return
        if q is None or not q.bid:
            return
        local = now.astimezone(IST)
        if local.time() >= SQUARE_OFF:
            await self._exit(t, "SQUARE_OFF")
        elif q.bid >= t.target2:
            await self._exit(t, "TARGET2")
        elif not t.t1_done and q.bid >= t.target1:
            await self._book_t1(t, q)
        elif t.entered_at and now - t.entered_at >= timedelta(minutes=t.max_hold_min):
            await self._exit(t, "TIME_STOP")
        else:
            c = self.closes5(t.index_code)
            d = 1 if t.action == "BUY_CE" else -1
            if c is not None and d * (c - t.index_stop) < 0:
                await self._exit(t, "INDEX_STOP")

    async def _book_t1(self, t: Trade, q: Tick) -> None:
        stop = next((o for o in t.working_sells() if o.purpose == "STOP"), None)
        if stop is None:
            return
        if t.lots >= 2:
            book_qty = (t.lots // 2) * t.lot_size
            remain = t.open_qty - book_qty
            trig = max(t.stop_now, tick_down(t.entry_price))
            if trig >= q.bid:
                trig = tick_down(q.bid - 0.1 * (q.bid - t.entry_price))
            if not await self._modify(t, stop, order_type="SL", qty=remain, price=self._stop_limit(trig), trigger=trig):
                return
            o = await self._new_order(t, "BOOK", "SELL", "LIMIT", book_qty, tick_down(q.bid), None)
            if not await self._place(t, o):
                await self._modify(t, stop, order_type="SL", qty=t.open_qty, price=self._stop_limit(trig), trigger=trig)
                return
            await self._save(t, t1_done=True, stop_now=trig)
            await self._event(t, "TARGET1", f"Booked {book_qty} at about {q.bid:.2f}; stop on the rest moved to {trig:.2f}")
        else:
            trig = tick_down(t.entry_price + 0.5 * (t.target1 - t.entry_price))
            if trig >= q.bid or not await self._modify(t, stop, order_type="SL", qty=stop.qty, price=self._stop_limit(trig), trigger=trig):
                return
            await self._save(t, t1_done=True, stop_now=trig)
            await self._event(t, "TARGET1", f"Target 1 reached; stop raised to {trig:.2f} to lock in profit")
        await self.alerts.send("EXIT", f"{t.index_code}: target 1 reached", f"{t.symbol} at ₹{q.bid:.2f}. Stop now ₹{t.stop_now:.2f}.",
                               index=t.index_code, data={"trade_id": t.id}, dedupe=f"t1:{t.id}")

    async def tighten(self, t: Trade, new_trigger: float, why: str) -> bool:
        """Raise the stop. Never lowers it."""
        q = self.quote(t.key)
        stop = next((o for o in t.working_sells() if o.purpose == "STOP"), None)
        if stop is None or q is None or not q.bid or new_trigger <= t.stop_now or new_trigger >= q.bid:
            return False
        trig = tick_down(new_trigger)
        if await self._modify(t, stop, order_type="SL", qty=stop.qty, price=self._stop_limit(trig), trigger=trig):
            await self._save(t, stop_now=trig)
            await self._event(t, "STOP_RAISED", f"Stop raised to {trig:.2f}: {why}")
            return True
        return False

    async def _check_position(self, t: Trade, now: datetime) -> None:
        """Compare with the broker. A sale made in the broker's own app counts as an exit, and our stop shrinks to match."""
        if t.mode != "LIVE" or self.live is None:
            return
        if t.checked_position_at and now - t.checked_position_at < timedelta(seconds=8):
            return
        t.checked_position_at = now
        try:
            net = await self.live.net_qty(t.exchange, t.symbol, t.row.get("contract_key") or "")
        except (OrderRejected, OrderUnknown):
            return
        if net is None or net >= t.open_qty:
            return
        await self._refresh(t)
        if net >= t.open_qty:
            return
        own = {o.broker_id for o in t.orders if o.broker_id}
        outside = await self.live.sold_elsewhere(t.exchange, t.symbol, own, t.row.get("contract_key") or "")
        qty = t.open_qty - max(net, 0)
        px = outside[1] if outside else (self.quote(t.key).bid if self.quote(t.key) else 0.0) or 0.0
        t.row["_outside_qty"] = int(t.row.get("_outside_qty", 0)) + qty
        t.row["_outside_value"] = float(t.row.get("_outside_value", 0.0)) + qty * px
        await self._account(t)
        await self._event(t, "SOLD_OUTSIDE_APP", f"{qty} units were sold outside the app")
        await self.alerts.send("RISK", f"{t.index_code}: position changed in {self.broker_name}", f"{qty} units of {t.symbol} were sold outside the app. "
                               "The stop-loss has been reduced to match.", index=t.index_code, data={"trade_id": t.id}, dedupe=f"outside:{t.id}:{t.open_qty}")
        if t.open_qty <= 0:
            for o in t.working_sells():
                await self._cancel(t, o)
            await self._close(t, now, reason="CLOSED_IN_KITE")
        else:
            await self._ensure_stop(t)

    # ---------- exits ----------

    async def _exit(self, t: Trade, reason: str) -> None:
        if t.state == "PROPOSED":
            await self._save(t, state="CANCELLED", note=reason)
            return
        if t.state == "ENTERING":
            o = t.latest("ENTRY")
            if o and o.working:
                await self._cancel(t, o)
            await self._account(t)
            if not t.filled_qty:
                await self._finish_entry(t, f"Cancelled: {reason}")
                return
            await self._save(t, state="OPEN", entered_at=utcnow(), stop_now=t.stop_loss)
        if t.state in ("EXITING", "CLOSED"):
            return
        await self._save(t, state="EXITING", exit_reason=reason)
        await self._event(t, "EXIT", reason.replace("_", " ").lower())
        for o in t.working_sells():
            if o.purpose == "BOOK":
                await self._cancel(t, o)
        await self._account(t)
        if t.open_qty <= 0:
            await self._close(t, utcnow())
            return
        q = self.quote(t.key)
        px = tick_down(q.bid) if q and q.bid else None
        stop = next((o for o in t.working_sells() if o.purpose == "STOP"), None)
        if stop is not None:
            ok = await self._modify(t, stop, order_type="LIMIT" if px else "MARKET", qty=t.open_qty, price=px)
            if ok:
                return
            await self._refresh_one(t, stop)
            await self._account(t)
            if t.open_qty <= 0:
                await self._close(t, utcnow())
                return
            if stop.working:
                return  # modification refused but stop still there: try again next loop
        o = await self._new_order(t, "EXIT", "SELL", "LIMIT" if px else "MARKET", t.open_qty, px, None)
        await self._place(t, o)

    async def _exiting(self, t: Trade, now: datetime, q: Tick | None) -> None:
        await self._account(t)
        if t.open_qty <= 0:
            await self._close(t, now)
            return
        working = t.working_sells()
        if not working:
            o = await self._new_order(t, "EXIT", "SELL", "MARKET", t.open_qty, None, None)
            await self._place(t, o)
            return
        for o in working:
            if o.order_type in ("LIMIT", "SL") and o.changed_at and now - o.changed_at > timedelta(seconds=ESCALATE_S):
                await self._modify(t, o, order_type="MARKET", qty=o.qty)

    async def _close(self, t: Trade, now: datetime, reason: str | None = None) -> None:
        await self._account(t)
        if reason is None and t.exit_reason is None:
            hit = any(o.purpose == "STOP" and o.filled for o in t.orders)
            reason = ("BREAKEVEN" if t.t1_done else "STOP") if hit else "CLOSED"
        reason = reason or t.exit_reason or "CLOSED"
        bought, buy_value = t.filled_qty, (t.entry_price or 0) * t.filled_qty
        sell_value = t.exit_value or 0.0
        orders = sum(1 for o in t.orders if o.filled > 0)
        ch = charges(ist_day(now), "BSE" if t.exchange == "BFO" else "NSE", buy_value, sell_value, max(orders, 1))
        gross = sell_value - buy_value
        await self._save(t, state="CLOSED", exited_at=now, exit_reason=reason, gross_pnl=round(gross, 2), charges=round(ch.total, 2),
                         net_pnl=round(gross - ch.total, 2), high_price=t.high_price, low_price=t.low_price)
        avg = sell_value / bought if bought else 0
        await self._event(t, "CLOSED", f"{reason.replace('_', ' ').lower()}: sold at an average {avg:.2f}; net ₹{gross - ch.total:,.0f} after ₹{ch.total:,.0f} charges")
        word = "profit" if gross - ch.total >= 0 else "loss"
        await self.alerts.send("EXIT", f"{t.index_code}: trade closed, {word} ₹{abs(gross - ch.total):,.0f}",
                               f"{t.symbol}: {reason.replace('_', ' ').lower()}, average exit ₹{avg:.2f} vs entry ₹{t.entry_price:.2f}"
                               f"{' (paper)' if t.mode == 'PAPER' else ''}.", index=t.index_code, data={"trade_id": t.id}, dedupe=f"closed:{t.id}")

    # ---------- restart ----------

    async def restore(self) -> None:
        rows = await self.pool.fetch("SELECT * FROM trades WHERE origin='desk' AND state = ANY($1::text[]) ORDER BY id", list(ACTIVE))
        for r in rows:
            t = Trade(dict(r), r["plan"]["key"])
            for o in await self.pool.fetch("SELECT * FROM orders WHERE trade_id=$1 ORDER BY id", t.id):
                t.orders.append(Order(o["id"], o["purpose"], o["tag"], o["side"], o["order_type"], o["qty"], o["price"], o["trigger_price"],
                                      o["broker_id"], o["status"], o["filled_qty"], o["avg_price"], o["modifications"], o["message"],
                                      o["created_at"], o["updated_at"]))
            self.trades[t.id] = t
            self.watch.add(t.key)
            async with t.lock:
                if t.mode == "PAPER":
                    await self._restore_paper(t)
                else:
                    await self._refresh(t)
                    if t.state == "OPEN":
                        await self._ensure_stop(t)
            await self._event(t, "RESTORED", f"Picked up after a restart in state {t.state}")
        if rows:
            await self.alerts.send("SYSTEM", "Trades recovered after a restart", f"{len(rows)} trade(s) picked up; stop-loss orders checked.",
                                   dedupe=f"restore:{utcnow():%Y%m%d%H%M}")

    async def _restore_paper(self, t: Trade) -> None:
        """Paper orders lived in memory. Rebuild what the position needs from the database."""
        for o in t.orders:
            if o.working:
                o.status, o.message = "CANCELLED", "server restarted"
                await self._save_order(o)
        await self._account(t)
        if t.state == "ENTERING":
            if t.filled_qty:
                await self._save(t, state="OPEN")
            else:
                await self._finish_entry(t, "Server restarted before the entry filled")
                return
        if t.state in ("OPEN", "EXITING") and t.open_qty > 0:
            if t.state == "EXITING":
                await self._save(t, state="OPEN")
                await self._exit(t, t.exit_reason or "RESTART")
            else:
                await self._ensure_stop(t)

    # ---------- views ----------

    def view(self, t: Trade) -> dict[str, Any]:
        r = t.row
        q = self.quote(t.key)
        mark = (q.bid or q.ltp) if q else None
        return {
            "id": t.id, "created_at": r["created_at"], "mode": r["mode"], "origin": r["origin"], "model": r["model"], "index": r["index_code"],
            "action": r["action"], "symbol": r["symbol"], "exchange": r["exchange"], "strike": r["strike"], "expiry": r["expiry"], "lots": r["lots"],
            "lot_size": r["lot_size"], "qty": r["lots"] * r["lot_size"], "state": r["state"], "confidence": r["confidence"],
            "entry_limit": r["entry_limit"], "entry_price": r["entry_price"], "stop_loss": r["stop_loss"], "stop_now": r["stop_now"],
            "target1": r["target1"], "target2": r["target2"], "index_entry": r["index_entry"], "index_stop": r["index_stop"],
            "index_target1": r["index_target1"], "index_target2": r["index_target2"], "risk_reward": r["risk_reward"],
            "filled_qty": r["filled_qty"], "open_qty": r["open_qty"], "t1_done": r["t1_done"], "ltp": mark,
            "unrealised": round(self.unrealised(t), 2) if r["state"] in ("OPEN", "EXITING") else None,
            "gross_pnl": r.get("gross_pnl"), "charges": r.get("charges"), "net_pnl": r.get("net_pnl"), "exit_reason": r.get("exit_reason"),
            "entered_at": r.get("entered_at"), "exited_at": r.get("exited_at"), "expires_at": r.get("expires_at"), "valid_until": r.get("valid_until"),
            "max_hold_min": r["max_hold_min"], "thesis": (r.get("plan") or {}).get("thesis", ""), "note": r.get("note", ""),
            "manage_note": t.manage_note,
        }
