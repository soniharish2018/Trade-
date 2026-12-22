"""Bar arrays and session-anchored resampling.

Index bars carry price only. NIFTY, SENSEX and BANK NIFTY are not traded, so they have no volume; volume and VWAP
come from the near-month future, aligned bar by bar in `attach_volume`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import numpy as np
from numpy.typing import NDArray

from ..clock import session_times
from ..domain import Candle
from .indicators import F

IST_OFFSET = 19800  # seconds; India has no daylight saving
OPEN_S = 9 * 3600 + 15 * 60
DAY_S = 86400


@dataclass(slots=True)
class Bars:
    ts: NDArray[np.int64]  # bar open, epoch seconds UTC
    o: F
    h: F
    l: F  # noqa: E741
    c: F
    v: F
    minutes: int  # 1440 for daily

    def __len__(self) -> int:
        return len(self.ts)

    @property
    def day(self) -> NDArray[np.int64]:
        """IST calendar day number."""
        return (self.ts + IST_OFFSET) // DAY_S

    @property
    def slot(self) -> NDArray[np.int64]:
        """Bar number within the session, counted from 09:15 IST."""
        return ((self.ts + IST_OFFSET) % DAY_S - OPEN_S) // (self.minutes * 60)

    @property
    def close_ts(self) -> NDArray[np.int64]:
        return self.ts + self.minutes * 60

    def head(self, n: int) -> Bars:
        return Bars(self.ts[:n], self.o[:n], self.h[:n], self.l[:n], self.c[:n], self.v[:n], self.minutes)

    def tail(self, n: int) -> Bars:
        k = max(0, len(self) - n)
        return Bars(self.ts[k:], self.o[k:], self.h[k:], self.l[k:], self.c[k:], self.v[k:], self.minutes)

    def slice(self, a: int, b: int) -> Bars:
        return Bars(self.ts[a:b], self.o[a:b], self.h[a:b], self.l[a:b], self.c[a:b], self.v[a:b], self.minutes)

    def closed(self, now: datetime) -> Bars:
        """Only bars that have finished. Decisions are never taken on a bar that is still forming."""
        return self.head(int(np.searchsorted(self.close_ts, int(now.timestamp()), side="right")))

    @classmethod
    def from_candles(cls, cs: Sequence[Candle], minutes: int) -> Bars:
        ts = np.array([int(c.ts.timestamp()) for c in cs], dtype=np.int64)
        a = np.array([(c.open, c.high, c.low, c.close, c.volume or 0.0) for c in cs], dtype=np.float64).reshape(-1, 5)
        return cls(ts, a[:, 0], a[:, 1], a[:, 2], a[:, 3], a[:, 4], minutes)

    def at(self, i: int) -> datetime:
        return datetime.fromtimestamp(int(self.ts[i]), UTC)


def day_of(n: int) -> date:
    return datetime.fromtimestamp(int(n) * DAY_S, UTC).date()


def attach_volume(index: Bars, future: Bars) -> Bars:
    """Same prices, with the future's traded volume in each bar. Bars with no match get zero volume."""
    v = np.zeros(len(index))
    if len(future):
        pos = np.searchsorted(future.ts, index.ts)
        pos = np.clip(pos, 0, len(future) - 1)
        hit = future.ts[pos] == index.ts
        v[hit] = future.v[pos[hit]]
    return Bars(index.ts, index.o, index.h, index.l, index.c, v, index.minutes)


def continuous_only(b: Bars) -> Bars:
    """Drop index bars from outside continuous trading: the closing auction (from 3 August 2026) and special
    evening sessions. In the auction the spot index barely moves while futures still trade, which would read as
    huge volume with no price change."""
    if len(b) == 0:
        return b
    end = np.array([_cash_end_s(int(d)) for d in np.unique(b.day)])
    idx = np.searchsorted(np.unique(b.day), b.day)
    tod = (b.ts + IST_OFFSET) % DAY_S
    keep = (tod >= OPEN_S) & (tod < end[idx])
    return Bars(b.ts[keep], b.o[keep], b.h[keep], b.l[keep], b.c[keep], b.v[keep], b.minutes)


def _cash_end_s(day_number: int) -> int:
    t = session_times(day_of(day_number)).cash_end
    return t.hour * 3600 + t.minute * 60


def resample(b: Bars, minutes: int) -> Bars:
    """Bigger bars, anchored to 09:15 so an hourly bar runs 09:15-10:15 as on Indian charts."""
    if len(b) == 0 or minutes == b.minutes:
        return b
    if minutes == 1440:
        group = b.day
    else:
        group = b.day * 10_000 + (b.slot * b.minutes) // minutes
    starts = np.flatnonzero(np.r_[True, group[1:] != group[:-1]])
    ends = np.r_[starts[1:], len(b)]
    if minutes == 1440:
        ts = b.day[starts] * DAY_S - IST_OFFSET
    else:
        ts = b.day[starts] * DAY_S - IST_OFFSET + OPEN_S + ((b.slot[starts] * b.minutes) // minutes) * minutes * 60
    return Bars(
        ts.astype(np.int64),
        b.o[starts],
        np.maximum.reduceat(b.h, starts),
        np.minimum.reduceat(b.l, starts),
        b.c[ends - 1],
        np.add.reduceat(b.v, starts),
        minutes,
    )


def to_rows(b: Bars) -> list[dict[str, Any]]:
    return [
        {"t": int(t), "o": round(float(o), 2), "h": round(float(h), 2), "l": round(float(lo), 2), "c": round(float(c), 2), "v": float(v)}
        for t, o, h, lo, c, v in zip(b.ts, b.o, b.h, b.l, b.c, b.v, strict=True)
    ]
