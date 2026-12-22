"""Slower inputs: contract master, global markets, FII/DII, holidays and scheduled events."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, timedelta
from typing import Any

from ..analysis.globalmkt import measured
from ..clock import STATIC_HOLIDAYS, ist_day
from ..domain import INDICES, IST, VIX_KEY, DataStatus, Flow, GlobalQuote, IndexCode, Phase, idx_key, utcnow
from ..hub import Hub
from ..providers.base import ProviderError
from .candles import SeriesStore

log = logging.getLogger(__name__)


async def load_contracts(hub: Hub) -> None:
    """The live feed's own keys are needed, so contracts come from the same provider that streams."""
    for name in hub.settings.order("live_feed_order"):
        p = hub.providers.get(name)
        if p is None or not hasattr(p, "contracts"):
            continue
        try:
            cs = await p.contracts()
        except ProviderError as e:
            log.warning("contracts from %s: %s", name, e)
            await hub.bus.health(name, False, f"contracts: {e}")
            continue
        today = ist_day(utcnow())
        hub.contracts = [c for c in cs if c.expiry >= today]
        await hub.pool.executemany(
            """INSERT INTO contracts (provider,provider_key,index_code,kind,expiry,strike,lot_size,tick_size,symbol)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
               ON CONFLICT (provider,provider_key) DO UPDATE SET lot_size=EXCLUDED.lot_size, tick_size=EXCLUDED.tick_size, updated_at=now()""",
            [(c.provider, c.provider_key, c.index.value, c.kind, c.expiry, c.strike, c.lot_size, c.tick_size, c.symbol) for c in hub.contracts],
        )
        log.info("contracts: %d from %s", len(hub.contracts), name)
        return
    raise ProviderError("no contract master available")


async def contracts_daily(hub: Hub) -> None:
    """Refresh the master before the open: new strikes, new weeklies, changed lot sizes, rolled futures."""
    while True:
        now = utcnow().astimezone(IST)
        nxt = now.replace(hour=8, minute=20, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        await load_contracts(hub)
        hub.resubscribe.set()


async def global_loop(hub: Hub, store: SeriesStore) -> None:
    """Merge every configured provider; the first that has an instrument wins. India VIX comes from the live feed."""
    stats_day: date | None = None
    while True:
        now = utcnow()
        merged: dict[str, GlobalQuote] = {}
        for name in ("upstox", "kite"):
            p = hub.providers.get(name)
            if p is None or not hasattr(p, "global_quotes"):
                continue
            try:
                for q in await p.global_quotes():
                    merged.setdefault(q.code, q)
                await hub.bus.health(f"{name}:global", True, "global markets")
            except ProviderError as e:
                await hub.bus.health(f"{name}:global", False, str(e))
        vix = hub.ticks.get(VIX_KEY)
        if vix:
            merged["INDIAVIX"] = GlobalQuote("INDIAVIX", "India VIX", "Volatility", vix.ltp, vix.prev_close, vix.recv_ts, vix.source)
        hub.globals_ = list(merged.values())
        if merged:
            minute = now.replace(second=0, microsecond=0)
            await hub.pool.executemany(
                "INSERT INTO global_quotes (code,ts,last,prev_close,source,latency_s) VALUES ($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING",
                [(q.code, minute, q.last, q.prev_close, q.source, q.latency_s) for q in merged.values()],
            )
            rows = [global_row(q, now) for q in merged.values()]
            await hub.bus.set_state("global", rows)
            await hub.bus.publish("global", rows)
        today = ist_day(now)
        if stats_day != today:
            await _global_stats(hub, store, today)
            stats_day = today
        await asyncio.sleep(hub.settings.global_poll_s)


def global_row(q: GlobalQuote, now: Any) -> dict[str, Any]:
    """Overseas quotes are never called LIVE when the source itself is delayed."""
    age = (now - q.ts).total_seconds()
    if age > 900:
        status = DataStatus.CLOSED
    elif q.latency_s > 5 or age > 60:
        status = DataStatus.DELAYED
    else:
        status = DataStatus.LIVE
    return {
        "code": q.code, "name": q.name, "group": q.group, "last": q.last, "prev_close": q.prev_close,
        "change_pct": None if q.change_pct is None else round(q.change_pct, 2), "ts": q.ts, "source": q.source,
        "latency_s": q.latency_s, "status": status,
    }


async def _global_stats(hub: Hub, store: SeriesStore, today: date) -> None:
    p = hub.providers.get("upstox")
    history: dict[str, list[tuple[date, float]]] = {}
    if p is not None:
        try:
            history = await p.global_daily()
            await hub.pool.executemany(
                "INSERT INTO global_daily (code,day,close,source) VALUES ($1,$2,$3,'upstox') ON CONFLICT (code,day) DO UPDATE SET close=EXCLUDED.close",
                [(c, d, v) for c, s in history.items() for d, v in s],
            )
        except ProviderError as e:
            log.warning("global history: %s", e)
    if not history:
        for r in await hub.pool.fetch("SELECT code, day, close FROM global_daily WHERE day > $1", today - timedelta(days=200)):
            history.setdefault(r["code"], []).append((r["day"], r["close"]))
    nifty = store.daily(idx_key(IndexCode.NIFTY), today)
    base = [(date.fromordinal(date(1970, 1, 1).toordinal() + int(d)), float(c)) for d, c in zip(nifty.day, nifty.c, strict=True)]
    if len(base) > 30:
        hub.global_stats = measured(history, base)


async def flows_loop(hub: Hub) -> None:
    """Exchanges publish provisional FII/DII figures in the evening."""
    while True:
        since = ist_day(utcnow()) - timedelta(days=45)
        p = hub.providers.get("upstox")
        if p is not None:
            try:
                fresh: list[Flow] = await p.flows(since)
                await hub.pool.executemany(
                    """INSERT INTO institutional_flows (day,participant,segment,buy_cr,sell_cr,long_contracts,short_contracts,source)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (day,participant,segment) DO UPDATE SET buy_cr=EXCLUDED.buy_cr,
                       sell_cr=EXCLUDED.sell_cr, long_contracts=EXCLUDED.long_contracts, short_contracts=EXCLUDED.short_contracts, fetched_at=now()""",
                    [(f.day, f.participant, f.segment, f.buy_cr, f.sell_cr, f.long_contracts, f.short_contracts, f.source) for f in fresh],
                )
                await hub.bus.health("fii_dii", True, "FII/DII flows")
            except ProviderError as e:
                await hub.bus.health("fii_dii", False, str(e))
        rows = await hub.pool.fetch("SELECT * FROM institutional_flows WHERE day >= $1 ORDER BY day", since)
        hub.flows = [
            Flow(r["day"], r["participant"], r["segment"], r["buy_cr"], r["sell_cr"], r["long_contracts"], r["short_contracts"], r["source"])
            for r in rows
        ]
        hour = utcnow().astimezone(IST).hour
        await asyncio.sleep(600 if 17 <= hour <= 22 else 3600)


async def calendar_loop(hub: Hub) -> None:
    while True:
        await refresh_calendar(hub)
        await asyncio.sleep(3600)


async def refresh_calendar(hub: Hub) -> None:
    p = hub.providers.get("upstox")
    if p is not None:
        try:
            rows = await p.holidays()
            for h in rows:
                await hub.pool.execute(
                    """INSERT INTO market_holidays (day, exchange, description, open_from, open_to, source) VALUES ($1,'NSE',$2,$3,$4,'upstox')
                       ON CONFLICT (day, exchange) DO UPDATE SET description=EXCLUDED.description, open_from=EXCLUDED.open_from, open_to=EXCLUDED.open_to""",
                    h["day"], h["description"], h["open"], h["close"],
                )
        except ProviderError as e:
            log.info("exchange calendar: %s", e)
    rows = await hub.pool.fetch("SELECT day, description, open_from, open_to FROM market_holidays")
    # The published circular stays as the floor: a feed that returns nothing must not open the market on a holiday.
    holidays = dict(STATIC_HOLIDAYS)
    special = {}
    for r in rows:
        if r["open_from"] and r["open_to"]:
            special[r["day"]] = (r["open_from"], r["open_to"])
        else:
            holidays[r["day"]] = r["description"]
    hub.clock.holidays, hub.clock.special = holidays, special
    now = utcnow()
    ev = [dict(r) for r in await hub.pool.fetch(
        "SELECT starts_at, country, title, importance, source_url, source FROM economic_events WHERE starts_at BETWEEN $1 AND $2 ORDER BY starts_at",
        now - timedelta(hours=6), now + timedelta(days=45))]
    today = ist_day(now)
    from ..clock import expiry_datetime

    for code in INDICES:
        for e in hub.expiries(code)[:3]:
            ev.append({"starts_at": expiry_datetime(e), "country": "IN", "title": f"{INDICES[code].name} options expiry",
                       "importance": 2 if e == today else 1, "source_url": None, "source": "Exchange contract master"})
    for d, name in holidays.items():
        if today <= d <= today + timedelta(days=45) and d.weekday() < 5:
            ev.append({"starts_at": _midnight(d), "country": "IN", "title": f"Market holiday: {name}", "importance": 1,
                       "source_url": None, "source": "NSE/BSE circular"})
    ev.sort(key=lambda e: e["starts_at"])
    hub.events = ev
    await hub.bus.set_state("events", ev)
    phase = hub.clock.phase(now)
    if phase in (Phase.HOLIDAY, Phase.CLOSED, Phase.PRE_MARKET):
        await hub.bus.set_state("next_open", hub.clock.next_open(now))


def _midnight(d: date) -> Any:
    from datetime import datetime, time

    return datetime.combine(d, time(0, 0), IST)
