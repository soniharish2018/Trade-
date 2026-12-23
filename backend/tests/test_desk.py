"""The trading desk, end to end against PostgreSQL, with paper and a live-like broker."""

import sys
from datetime import date, datetime, time, timedelta

import pytest

import app.trading.desk as desk_mod
from app.alerts.push import Alerts
from app.bus import Bus
from app.clock import MarketClock
from app.domain import IST, Phase, Tick, utcnow
from app.trading.broker import OrderUnknown, PaperBroker
from app.trading.desk import Desk
from app.trading.limits import TradingConfig

pytestmark = pytest.mark.integration
KEY = "OPT:NIFTY:2026-12-29:26000:CE"


@pytest.fixture(autouse=True)
def mid_morning(monkeypatch):
    """The desk refuses entries close to the 15:05 square-off, so every test runs at 11:00 IST whatever the wall clock says."""
    real = desk_mod.utcnow
    start = real()
    eleven = datetime.combine(start.astimezone(IST).date(), time(11, 0), IST)

    def now():
        return eleven + (real() - start)

    monkeypatch.setattr(desk_mod, "utcnow", now)
    monkeypatch.setattr(sys.modules[__name__], "utcnow", now)


class AlwaysOpen(MarketClock):
    def phase(self, now):
        return Phase.OPEN


class FakeLive(PaperBroker):
    """Behaves like Zerodha: keeps a net position, can lose the reply to an order, can see sales made elsewhere."""

    mode = "LIVE"

    def __init__(self, quote):
        super().__init__(quote)
        self.fail_next = False
        self.placed = 0
        self.outside = 0

    async def place(self, o):
        oid = await super().place(o)
        self.placed += 1
        if self.fail_next:
            self.fail_next = False
            raise OrderUnknown("read timeout")
        return oid

    async def net_qty(self, exchange, symbol, instrument=""):
        net = 0
        for p in self.book.values():
            net += p.filled if p.o.side == "BUY" else -p.filled
        return net - self.outside

    async def sold_elsewhere(self, exchange, symbol, own, instrument=""):
        return (self.outside, 104.0) if self.outside else None


class Env:
    def __init__(self, pool, cfg, live=False):
        self.pool = pool
        self.ticks = {}
        self.spot = {"NIFTY": 26000.0}
        self.close5 = {"NIFTY": 26000.0}
        self.live = FakeLive(self.ticks.get) if live else None
        self.desk = Desk(pool, Bus(), AlwaysOpen(), Alerts(pool, Bus(), None), self.ticks.get, self.spot.get, self.live, self.close5.get)
        self.desk.cfg = cfg

    def tick(self, ltp, bid, ask):
        t = Tick(KEY, utcnow(), ltp, "test", bid=bid, ask=ask)
        self.ticks[KEY] = t
        self.desk.on_tick(t)
        if self.live:
            self.live.on_tick(t)

    async def propose(self, **k):
        plan = {"action": "BUY_CE", "thesis": "breakout", "entry_low": 25990, "entry_high": 26010, "stop": 25950, "target1": 26080, "target2": 26130,
                "confidence": 70}
        prem = {"entry_limit": 101.0, "entry_ref": 100.0, "stop": 90.0, "target1": 115.0, "target2": 125.0, "risk_per_unit": 11.0, "risk_reward": 1.3,
                "strike": 26000.0, "cost": 1.0, "risk_reward2": 2.2, "contract": "C2", "symbol": "NIFTY26D2926000CE", "side": "CE"}
        args = dict(index="NIFTY", model="m", scout_id=None, decider_id=None, plan=plan, prem=prem, lot_size=65, expiry=date(2026, 12, 29),
                    symbol="NIFTY26D2926000CE", exchange="NFO", contract_key="123", key=KEY, confidence=70, valid_minutes=5, max_hold=60,
                    index_levels={"entry": 26000, "stop": 25950, "target1": 26080, "target2": 26130})
        return await self.desk.propose(**(args | k))

    async def step(self, n=2):
        for _ in range(n):
            await self.desk.step_all()

    def check_never_short(self, t):
        working = sum(o.unfilled for o in t.working_sells())
        assert working <= t.open_qty, f"working sells {working} > open {t.open_qty}"


PAPER = TradingConfig.from_dict({"mode": "PAPER", "max_lots": 2})


async def test_paper_trade_full_life(pool):
    env = Env(pool, PAPER)
    t = await env.propose()
    assert t.state == "ENTERING" and t.lots == 2
    env.tick(100.2, 99.9, 101.5)  # offer above the limit: wait
    await env.step()
    assert t.latest("ENTRY") is None
    env.tick(100.2, 99.9, 100.3)
    await env.step()
    assert t.state == "OPEN" and t.filled_qty == 130 and t.entry_price == pytest.approx(100.3)
    stop = t.latest("STOP")
    assert stop.status == "TRIGGER_PENDING" and stop.qty == 130 and stop.trigger == 90.0
    env.check_never_short(t)

    env.tick(115.5, 115.2, 115.6)  # target 1
    await env.step()
    assert t.t1_done and t.open_qty == 65 and t.stop_now == pytest.approx(100.3)
    assert t.latest("STOP").qty == 65 and t.latest("BOOK").status == "COMPLETE"
    env.check_never_short(t)

    env.tick(100.0, 99.8, 100.2)  # back to entry: breakeven stop fills
    await env.step()
    row = await pool.fetchrow("SELECT * FROM trades WHERE id=$1", t.id)
    assert row["state"] == "CLOSED" and row["exit_reason"] == "BREAKEVEN"
    assert row["gross_pnl"] == pytest.approx(65 * 115.2 + 65 * 99.8 - 130 * 100.3)
    assert 0 < row["charges"] < 150 and row["net_pnl"] == pytest.approx(row["gross_pnl"] - row["charges"])
    kinds = [r["kind"] for r in await pool.fetch("SELECT kind FROM trade_events WHERE trade_id=$1 ORDER BY id", t.id)]
    assert kinds[:4] == ["ENTERING", "ENTRY_SENT", "FILLED", "STOP_PLACED"] and "TARGET1" in kinds and kinds[-1] == "CLOSED"


async def test_index_stop_time_stop_and_square_off_rules(pool):
    env = Env(pool, PAPER)
    t = await env.propose()
    env.tick(100.2, 99.9, 100.3)
    await env.step()
    env.close5["NIFTY"] = 25940.0  # a 5-minute close below the index stop
    env.tick(96.0, 95.8, 96.2)
    await env.step(3)
    row = await pool.fetchrow("SELECT state, exit_reason FROM trades WHERE id=$1", t.id)
    assert row["state"] == "CLOSED" and row["exit_reason"] == "INDEX_STOP"


async def test_entry_expires_when_the_price_runs_away(pool):
    env = Env(pool, PAPER)
    t = await env.propose(valid_minutes=1)
    env.spot["NIFTY"] = 26150.0  # out of the entry range
    env.tick(170.0, 169.8, 170.2)
    await env.step()
    await pool.execute("UPDATE trades SET valid_until=now() - interval '1 second' WHERE id=$1", t.id)
    t.row["valid_until"] = utcnow() - timedelta(seconds=1)
    await env.step()
    assert t.state == "EXPIRED" and t.latest("ENTRY") is None


async def test_restart_rebuilds_the_stop(pool):
    env = Env(pool, PAPER)
    t = await env.propose()
    env.tick(100.2, 99.9, 100.3)
    await env.step()
    assert t.state == "OPEN"
    env2 = Env(pool, PAPER)  # new process: paper orders are gone
    env2.ticks.update(env.ticks)
    await env2.desk.restore()
    t2 = env2.desk.trades[t.id]
    stops = [o for o in t2.orders if o.purpose == "STOP"]
    assert [o.status for o in stops] == ["CANCELLED", "TRIGGER_PENDING"] and stops[-1].qty == 130
    env2.check_never_short(t2)


async def test_approval_flow(pool):
    cfg = TradingConfig.from_dict({"mode": "APPROVE", "risk_per_trade": 5000, "max_daily_loss": 10000, "max_lots": 2})
    env = Env(pool, cfg, live=True)
    t = await env.propose()
    assert t.state == "PROPOSED" and t.mode == "LIVE"
    assert await env.propose() == "Another trade is waiting for approval"
    assert await env.desk.reject(t.id) is None and t.state == "CANCELLED"
    t2 = await env.propose()
    await pool.execute("UPDATE trades SET expires_at=now() - interval '1 second' WHERE id=$1", t2.id)
    t2.row["expires_at"] = utcnow() - timedelta(seconds=1)
    assert await env.desk.approve(t2.id) == "Approval came too late"
    alerts = await pool.fetch("SELECT kind FROM alerts WHERE kind='APPROVAL'")
    assert len(alerts) == 2


async def test_lost_reply_never_sends_the_order_twice(pool):
    cfg = TradingConfig.from_dict({"mode": "AUTO", "risk_per_trade": 5000, "max_daily_loss": 10000, "max_lots": 2})
    env = Env(pool, cfg, live=True)
    t = await env.propose()
    env.live.fail_next = True
    env.tick(100.2, 99.9, 100.3)
    await env.step(3)
    assert env.live.placed == 2  # one entry (reply lost, found by tag) + one stop
    assert t.state == "OPEN" and t.filled_qty == 130
    entry = t.latest("ENTRY")
    assert entry.broker_id is not None and entry.status == "COMPLETE"


async def test_sale_in_kite_shrinks_the_stop(pool):
    cfg = TradingConfig.from_dict({"mode": "AUTO", "risk_per_trade": 5000, "max_daily_loss": 10000, "max_lots": 2})
    env = Env(pool, cfg, live=True)
    t = await env.propose()
    env.tick(100.2, 99.9, 100.3)
    await env.step(2)
    env.live.outside = 65  # the user sold one lot in the Kite app
    t.checked_position_at = None
    env.tick(104.2, 104.0, 104.4)
    await env.step()
    assert t.open_qty == 65 and t.latest("STOP").qty == 65
    env.check_never_short(t)


async def test_daily_loss_limit_closes_everything(pool):
    cfg = TradingConfig.from_dict({"mode": "PAPER", "max_lots": 2, "risk_per_trade": 900, "max_daily_loss": 1200})
    env = Env(pool, cfg)
    t = await env.propose()
    assert not isinstance(t, str), t
    assert t.lots == 1  # one lot risks about ₹780, so ₹900 per trade allows one
    env.tick(100.2, 99.9, 100.3)
    await env.step()
    env.tick(80.0, 79.0, 80.5)  # gaps through the stop; the stop's limit price is not reached
    await env.step(3)
    row = await pool.fetchrow("SELECT state, exit_reason, net_pnl FROM trades WHERE id=$1", t.id)
    assert row["state"] == "CLOSED" and row["exit_reason"] == "DAILY_LOSS_LIMIT", row
    assert row["net_pnl"] < -1200
    assert await env.propose() == "Daily loss limit of ₹1,200 reached"


async def test_kill_switch(pool):
    env = Env(pool, PAPER)
    t = await env.propose()
    env.tick(100.2, 99.9, 100.3)
    await env.step()
    assert await env.desk.kill() == 1
    await env.step(2)
    assert t.state == "CLOSED" and env.desk.cfg.mode == "OFF"
    assert await env.propose() == "Trading is switched off"
