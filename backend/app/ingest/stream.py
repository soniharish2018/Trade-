"""Live ticks: connect, normalise, build bars, fan out."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from ..clock import ist_day
from ..db import upsert_candles
from ..domain import INDICES, IndexCode, Tick, utcnow
from ..hub import ALL, Hub
from ..providers.base import AuthRequired, ProviderError, Subscription
from ..signals.contracts import is_monthly_only, pick_expiry
from .candles import BarBuilder, SeriesStore

log = logging.getLogger(__name__)
WING = 15  # strikes each side of the money
SILENCE = 45  # seconds without any message in market hours before we reconnect


def active_expiries(hub: Hub, code: IndexCode) -> list:
    """The nearest expiry (it shows positioning) and the one the strategy would trade."""
    today = ist_day(utcnow())
    exps = hub.expiries(code, today)
    if not exps:
        return []
    trade = pick_expiry(exps, today, hub.clock, hub.params, is_monthly_only(exps))
    return sorted({exps[0], *([trade] if trade else [])})


def build_subscription(hub: Hub) -> tuple[Subscription, dict[IndexCode, float]]:
    options: list = []
    centre: dict[IndexCode, float] = {}
    for code in ALL:
        spot = hub.spot(code)
        if spot is None:
            continue
        centre[code] = spot
        for exp in active_expiries(hub, code):
            cs = hub.option_contracts(code, exp)
            strikes = sorted({c.strike for c in cs if c.strike})
            if not strikes:
                continue
            i = min(range(len(strikes)), key=lambda k: abs(strikes[k] - spot))
            keep = set(strikes[max(0, i - WING) : i + WING + 1])
            options += [c for c in cs if c.strike in keep]
    futs = tuple(f for f in (hub.near_future(c) for c in ALL) if f)
    return Subscription(ALL, futs, tuple(options)), centre


async def run_stream(hub: Hub, store: SeriesStore, builder: BarBuilder) -> None:
    """Try each live feed in order. A feed that needs a login is skipped until someone logs in."""
    names = [n for n in hub.settings.order("live_feed_order") if hasattr(hub.providers.get(n), "stream")]
    if not names:
        raise AuthRequired("no live feed configured: set UPSTOX_ACCESS_TOKEN, or KITE_API_KEY and log in")
    last: Exception | None = None
    for name in names:
        try:
            await _pump(hub, store, builder, name)
            return
        except (ProviderError, OSError, TimeoutError) as e:
            last = e
            await hub.bus.health(name, False, f"feed: {e}", needs_login=int(isinstance(e, AuthRequired)))
            log.warning("feed %s stopped: %s", name, e)
        except Exception as e:  # websockets raises its own hierarchy
            last = e
            await hub.bus.health(name, False, f"feed: {type(e).__name__}")
            log.warning("feed %s stopped: %s: %s", name, type(e).__name__, e)
    hub.feed_name = None
    raise ProviderError(f"all live feeds are down ({last})")


async def _pump(hub: Hub, store: SeriesStore, builder: BarBuilder, name: str) -> None:
    provider = hub.providers[name]
    while True:
        hub.resubscribe.clear()
        sub, _ = build_subscription(hub)
        log.info("feed %s: %d futures, %d options", name, len(sub.futures), len(sub.options))
        gen = provider.stream(sub)
        restart = False
        waiter = asyncio.create_task(hub.resubscribe.wait())
        try:
            while True:
                nxt = asyncio.ensure_future(anext(gen))
                quiet = SILENCE if hub.clock.is_index_live(utcnow()) else 600
                done, _ = await asyncio.wait({nxt, waiter}, timeout=quiet, return_when=asyncio.FIRST_COMPLETED)
                if nxt not in done:
                    nxt.cancel()
                    await asyncio.gather(nxt, return_exceptions=True)
                    if waiter in done:
                        restart = True
                        break
                    raise ProviderError(f"no data for {quiet}s")
                try:
                    ticks: list[Tick] = nxt.result()
                except StopAsyncIteration as e:
                    raise ProviderError("feed closed") from e
                if hub.feed_name != name:
                    hub.feed_name = name
                    await hub.bus.health(name, True, "live feed connected")
                for t in ticks:
                    hub.on_tick(t)
                    if not t.key.startswith("OPT:"):
                        bar = builder.on_tick(t)
                        if bar:
                            store.put(t.key, "1m", [bar], official=False)
                            await upsert_candles(hub.pool, t.key, "1m", [bar], "ticks")
        finally:
            waiter.cancel()
            await gen.aclose()
        if not restart:
            return


async def flush_bars(hub: Hub, store: SeriesStore, builder: BarBuilder) -> None:
    while True:
        await asyncio.sleep(1)
        for key, bar in builder.flush(utcnow()):
            store.put(key, "1m", [bar], official=False)
            await upsert_candles(hub.pool, key, "1m", [bar], "ticks")


def tick_message(t: Tick) -> dict[str, Any]:
    chg = t.ltp - t.prev_close if t.prev_close else None
    return {
        "key": t.key,
        "ltp": t.ltp,
        "change": None if chg is None else round(chg, 2),
        "change_pct": None if chg is None or not t.prev_close else round(chg / t.prev_close * 100, 2),
        "open": t.open,
        "high": t.high,
        "low": t.low,
        "prev_close": t.prev_close,
        "ts": t.ts,
    }


async def fan_out(hub: Hub) -> None:
    """Send changed prices to connected apps four times a second, and keep the latest in Redis."""
    beat = 0
    while True:
        await asyncio.sleep(0.25)
        beat += 1
        keys = [k for k in hub.changed if not k.startswith("OPT:")]
        if keys:
            hub.changed.difference_update(keys)
            await hub.bus.publish("ticks", [tick_message(hub.ticks[k]) for k in keys])
            for k in keys:
                await hub.bus.set_state(f"tick:{k}", tick_message(hub.ticks[k]) | {"recv_ts": hub.ticks[k].recv_ts})
        if beat % 40 == 0:
            await _check_drift(hub)
            t = max((x.recv_ts for x in hub.ticks.values()), default=None)
            live = t is not None and utcnow() - t < timedelta(seconds=10)
            await hub.bus.set_state(
                "feed", {"provider": hub.feed_name, "last_tick_at": t, "flowing": live, "phase": hub.clock.phase(utcnow())}
            )


async def _check_drift(hub: Hub) -> None:
    """Re-centre the option strikes when the index has moved half the subscribed width, or options are missing."""
    subscribed: dict[str, list[float]] = {}
    for k in hub.ticks:
        if k.startswith("OPT:"):
            _, code, _exp, strike, _side = k.split(":")
            subscribed.setdefault(code, []).append(float(strike))
    for code in INDICES:
        spot = hub.spot(code)
        if spot is None or not hub.option_contracts(code, (active_expiries(hub, code) or [ist_day(utcnow())])[0]):
            continue
        ks = subscribed.get(code)
        if not ks:
            # Options were not in the first subscription because the spot was unknown when it was built.
            if not hub.resubscribe.is_set() and hub.clock.is_fno_live(utcnow()):
                hub.resubscribe.set()
            return
        width = max(ks) - min(ks)
        if width and not (min(ks) + 0.25 * width <= spot <= max(ks) - 0.25 * width):
            for k in [k for k in hub.ticks if k.startswith(f"OPT:{code}:")]:
                del hub.ticks[k]
            hub.resubscribe.set()
            return
