"""One-minute bars from ticks, history backfill, and reconciliation against the provider's official bars."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

import numpy as np

from ..analysis.bars import Bars, attach_volume, continuous_only, resample
from ..clock import MarketClock, ist_day
from ..db import fetch_candles, upsert_candles
from ..domain import INDICES, VIX_KEY, Candle, IndexCode, Phase, Tick, fut_key, idx_key, utcnow
from ..hub import Hub

log = logging.getLogger(__name__)
HISTORY_DAYS = 48  # calendar days of 1m bars, enough for 30 sessions
GRACE = timedelta(seconds=2)


@dataclass(slots=True)
class _Open:
    minute: int
    o: float
    h: float
    l: float  # noqa: E741
    c: float
    vol_base: int | None
    vol: int | None
    oi: float | None


class BarBuilder:
    """Ticks in, finished one-minute bars out. Volume is the change in the exchange's cumulative count."""

    def __init__(self, clock: MarketClock):
        self.clock = clock
        self.cur: dict[str, _Open] = {}
        self.last_vol: dict[str, tuple[date, int]] = {}

    def on_tick(self, t: Tick) -> Candle | None:
        phase = self.clock.phase(t.ts)
        ok = phase is Phase.OPEN or (phase is Phase.CLOSING_AUCTION and t.key.startswith("FUT:"))
        if not ok:
            return None
        minute = int(t.ts.timestamp()) // 60 * 60
        b = self.cur.get(t.key)
        done: Candle | None = None
        if b is not None and minute < b.minute:
            return None
        if b is None or minute > b.minute:
            if b is not None:
                done = self._finish(t.key, b)
            seen = self.last_vol.get(t.key)
            day = ist_day(t.ts)
            base = seen[1] if seen and seen[0] == day else t.volume
            b = self.cur[t.key] = _Open(minute, t.ltp, t.ltp, t.ltp, t.ltp, base, t.volume, t.oi)
        b.h, b.l, b.c = max(b.h, t.ltp), min(b.l, t.ltp), t.ltp
        if t.volume is not None:
            b.vol = t.volume
        if t.oi is not None:
            b.oi = t.oi
        return done

    def _finish(self, key: str, b: _Open) -> Candle:
        ts = datetime.fromtimestamp(b.minute, UTC)
        vol = max(0, b.vol - b.vol_base) if b.vol is not None and b.vol_base is not None else 0
        if b.vol is not None:
            self.last_vol[key] = (ist_day(ts), b.vol)
        return Candle(ts, b.o, b.h, b.l, b.c, float(vol), b.oi)

    def flush(self, now: datetime) -> list[tuple[str, Candle]]:
        """Close bars whose minute is over even if no newer tick arrived."""
        cut = int((now - GRACE).timestamp()) // 60 * 60
        out = [(k, self._finish(k, b)) for k, b in self.cur.items() if b.minute < cut]
        for k, _ in out:
            del self.cur[k]
        return out


@dataclass
class SeriesStore:
    """Rolling 1m history per key plus daily bars. Finished bars only."""

    m1: dict[str, dict[int, Candle]] = field(default_factory=dict)
    d1: dict[str, dict[int, Candle]] = field(default_factory=dict)
    _hist5: dict[str, tuple[int, Bars]] = field(default_factory=dict)

    def put(self, key: str, tf: str, bars: list[Candle], *, official: bool) -> None:
        store = (self.m1 if tf == "1m" else self.d1).setdefault(key, {})
        for b in bars:
            k = int(b.ts.timestamp())
            if official or k not in store:
                store[k] = b
        if official:
            self._hist5.pop(key, None)

    def trim(self, before: datetime) -> None:
        cut = int(before.timestamp())
        for store in self.m1.values():
            for k in [k for k in store if k < cut]:
                del store[k]
        self._hist5.clear()

    def bars(self, key: str, tf: str = "1m") -> Bars:
        store = (self.m1 if tf == "1m" else self.d1).get(key, {})
        return Bars.from_candles([store[k] for k in sorted(store)], 1 if tf == "1m" else 1440)

    def five(self, code: IndexCode, today: date) -> Bars:
        """5m index bars carrying futures volume. Past days are cached; today is rebuilt from 1m bars."""
        start = int(datetime.combine(today, datetime.min.time(), UTC).timestamp()) - 19800
        ik, fk = idx_key(code), fut_key(code)

        def part(key: str, past: bool) -> Bars:
            s = self.m1.get(key, {})
            return Bars.from_candles([s[k] for k in sorted(s) if (k < start) == past], 1)

        cached = self._hist5.get(ik)
        if cached is None or cached[0] != start or fk not in self._hist5:
            h = resample(continuous_only(attach_volume(part(ik, True), part(fk, True))), 5)
            cached = (start, h)
            self._hist5[ik] = cached
            self._hist5[fk] = (start, h)
        t = resample(continuous_only(attach_volume(part(ik, False), part(fk, False))), 5)
        h = cached[1]
        if len(t) == 0:
            return h
        return Bars(
            np.r_[h.ts, t.ts], np.r_[h.o, t.o], np.r_[h.h, t.h], np.r_[h.l, t.l], np.r_[h.c, t.c], np.r_[h.v, t.v], 5
        )

    def daily(self, key: str, today: date) -> Bars:
        """Finished sessions only."""
        b = self.bars(key, "1d")
        cut = (today - date(1970, 1, 1)).days
        return b.head(int(np.searchsorted(b.day, cut, side="left")))


async def load_history(hub: Hub, store: SeriesStore) -> None:
    """Memory from the database first, then ask the provider only for what is missing."""
    now = utcnow()
    today = ist_day(now)
    since_1m, since_1d = now - timedelta(days=HISTORY_DAYS), now - timedelta(days=420)
    keys = [idx_key(c) for c in INDICES] + [VIX_KEY] + [fut_key(c) for c in INDICES]
    for key in keys:
        store.put(key, "1m", await fetch_candles(hub.pool, key, "1m", since_1m), official=True)
        store.put(key, "1d", await fetch_candles(hub.pool, key, "1d", since_1d), official=True)
    for key in keys:
        contract = None
        start = since_1m
        if key.startswith("FUT:"):
            code = IndexCode(key[4:])
            contract = hub.near_future(code)
            if contract is None:
                continue
            # Before the previous expiry this contract was not the front month and its volume was tiny. Using it would
            # make normal volume look like a surge, so those days stay empty.
            start = max(start, datetime.combine(_previous_expiry(contract.expiry), datetime.min.time(), UTC) + timedelta(hours=12))
        have = store.m1.get(key, {})
        last = max(have) if have else None
        frm = max(start, datetime.fromtimestamp(last, UTC) - timedelta(days=1)) if last else start
        try:
            name, bars = await hub.first("candles_order", "candles", key, "1m", frm, now, contract)
            bars = [b for b in bars if b.ts + timedelta(minutes=1) <= now]
            await upsert_candles(hub.pool, key, "1m", bars, name)
            store.put(key, "1m", bars, official=True)
            if not key.startswith("FUT:"):
                name, days = await hub.first("candles_order", "candles", key, "1d", since_1d, now)
                days = [d for d in days if ist_day(d.ts) < today]
                await upsert_candles(hub.pool, key, "1d", days, name)
                store.put(key, "1d", days, official=True)
            log.info("history %s: %d one-minute bars, %d days", key, len(store.m1.get(key, {})), len(store.d1.get(key, {})))
        except Exception as e:
            log.warning("history for %s: %s", key, e)
            await hub.bus.health("history", False, f"{key}: {e}")
    vix = store.daily(VIX_KEY, today)
    hub.vix_history = [float(x) for x in vix.c[-252:]]


def _previous_expiry(expiry: date) -> date:
    """Last month's same-weekday-in-month expiry, near enough to know when the contract became the front month."""
    first = expiry.replace(day=1) - timedelta(days=1)
    while first.weekday() != expiry.weekday():
        first -= timedelta(days=1)
    return first


async def reconcile(hub: Hub, store: SeriesStore) -> None:
    """Replace tick-built bars with the provider's own, and fill gaps left by a dropped connection."""
    while True:
        await asyncio.sleep(180)
        now = utcnow()
        if not hub.clock.is_fno_live(now):
            continue
        start = now - timedelta(minutes=30)
        for code in INDICES:
            for key, c in ((idx_key(code), None), (fut_key(code), hub.near_future(code))):
                if key.startswith("FUT:") and c is None:
                    continue
                try:
                    name, bars = await hub.first("candles_order", "candles", key, "1m", start, now, c)
                except Exception as e:
                    log.warning("reconcile %s: %s", key, e)
                    continue
                bars = [b for b in bars if b.ts + timedelta(seconds=90) <= now]
                await upsert_candles(hub.pool, key, "1m", bars, name)
                store.put(key, "1m", bars, official=True)
