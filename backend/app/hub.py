"""In-memory state of the worker. Every live number the engines use passes through here, with its timestamp."""

from __future__ import annotations

import asyncio
import logging
import random
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import asyncpg

from .analysis.options import ChainView
from .bus import Bus
from .clock import MarketClock, ist_day
from .config import Settings
from .domain import (
    INDICES,
    Component,
    Contract,
    DataStatus,
    Flow,
    GlobalQuote,
    IndexCode,
    OptionChain,
    Phase,
    Tick,
    idx_key,
    utcnow,
)
from .providers.base import AuthRequired, ProviderError
from .signals.params import DEFAULT_PARAMS, StrategyParams

log = logging.getLogger(__name__)

LIVE_AGE = timedelta(seconds=5)
DELAYED_AGE = timedelta(seconds=120)


def data_status(tick: Tick | None, phase: Phase, now: datetime) -> DataStatus:
    """LIVE only while fresh ticks are arriving. Age counts from when we received it, and a tick whose exchange time
    is far behind is not live either, however recently it reached us."""
    if tick is None:
        return DataStatus.UNAVAILABLE
    age = now - tick.recv_ts
    lag = tick.recv_ts - tick.ts
    fresh = age <= LIVE_AGE and lag <= timedelta(seconds=15)
    if phase is Phase.OPEN:
        if fresh:
            return DataStatus.LIVE
        return DataStatus.DELAYED if age <= DELAYED_AGE else DataStatus.UNAVAILABLE
    if phase in (Phase.PRE_OPEN, Phase.CLOSING_AUCTION) and fresh:
        return DataStatus.LIVE
    return DataStatus.CLOSED


@dataclass
class Hub:
    settings: Settings
    pool: asyncpg.Pool
    bus: Bus
    providers: dict[str, Any]
    clock: MarketClock = field(default_factory=MarketClock)
    params: StrategyParams = DEFAULT_PARAMS
    risk_free: float = 0.06

    ticks: dict[str, Tick] = field(default_factory=dict)
    changed: set[str] = field(default_factory=set)
    contracts: list[Contract] = field(default_factory=list)
    chains: dict[tuple[IndexCode, date], OptionChain] = field(default_factory=dict)
    views: dict[IndexCode, ChainView] = field(default_factory=dict)
    globals_: list[GlobalQuote] = field(default_factory=list)
    global_stats: dict[str, dict[str, float]] = field(default_factory=dict)
    flows: list[Flow] = field(default_factory=list)
    news: dict[IndexCode, Component] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    vix_history: list[float] = field(default_factory=list)
    context: dict[IndexCode, Any] = field(default_factory=dict)
    tick_waiters: list[Callable[[Tick], None]] = field(default_factory=list)
    resubscribe: asyncio.Event = field(default_factory=asyncio.Event)
    feed_name: str | None = None

    # ---------- contracts ----------

    def near_future(self, code: IndexCode, day: date | None = None) -> Contract | None:
        day = day or ist_day(utcnow())
        futs = [c for c in self.contracts if c.index is code and c.kind == "FUT" and c.expiry >= day]
        return min(futs, key=lambda c: c.expiry) if futs else None

    def expiries(self, code: IndexCode, day: date | None = None) -> list[date]:
        day = day or ist_day(utcnow())
        return sorted({c.expiry for c in self.contracts if c.index is code and c.kind != "FUT" and c.expiry >= day})

    def option_contracts(self, code: IndexCode, expiry: date) -> list[Contract]:
        return [c for c in self.contracts if c.index is code and c.expiry == expiry and c.kind in ("CE", "PE")]

    def spot(self, code: IndexCode) -> float | None:
        t = self.ticks.get(idx_key(code))
        return t.ltp if t else None

    # ---------- providers ----------

    async def first(self, order: str, method: str, *args: Any, **kw: Any) -> tuple[str, Any]:
        """Call `method` on each configured provider in order until one answers. Health is recorded for each."""
        errors: list[str] = []
        for name in self.settings.order(order):
            p = self.providers.get(name)
            if p is None or not hasattr(p, method):
                continue
            try:
                res = await getattr(p, method)(*args, **kw)
                await self.bus.health(name, True, method)
                return name, res
            except AuthRequired as e:
                await self.bus.health(name, False, str(e), needs_login=1)
                errors.append(f"{name}: {e}")
            except ProviderError as e:
                await self.bus.health(name, False, f"{method}: {e}")
                errors.append(f"{name}: {e}")
        if not errors:
            raise AuthRequired(f"no provider is configured for {method}")
        raise ProviderError("; ".join(errors))

    def on_tick(self, t: Tick) -> None:
        old = self.ticks.get(t.key)
        if old is not None:
            if t.ts < old.ts:
                return  # late packet
            # A price-only packet keeps the fields it did not carry.
            for f in ("prev_close", "open", "high", "low", "volume", "oi", "atp", "bid", "ask", "bid_qty", "ask_qty", "iv",
                      "delta", "gamma", "theta", "vega"):
                if getattr(t, f) is None:
                    setattr(t, f, getattr(old, f))
        self.ticks[t.key] = t
        self.changed.add(t.key)
        for w in self.tick_waiters:
            w(t)


async def supervise(hub: Hub, name: str, run: Callable[[], Awaitable[None]]) -> None:
    """Keep a task alive. A crash is logged, shown as unhealthy, and retried with growing delays."""
    fails: dict[str, int] = defaultdict(int)
    while True:
        started = asyncio.get_running_loop().time()
        try:
            await run()
            return
        except asyncio.CancelledError:
            raise
        except AuthRequired as e:
            await hub.bus.health(f"task:{name}", False, str(e))
            await asyncio.sleep(20)
        except Exception as e:
            if asyncio.get_running_loop().time() - started > 120:
                fails[name] = 0
            fails[name] += 1
            log.exception("%s failed", name) if not isinstance(e, ProviderError) else log.warning("%s: %s", name, e)
            try:
                await hub.bus.health(f"task:{name}", False, f"{type(e).__name__}: {e}")
            except Exception:
                log.warning("could not record health for %s", name)
            await asyncio.sleep(min(60, 2 ** min(fails[name], 6)) * (0.8 + random.random() * 0.4))


ALL = tuple(INDICES)
