"""One simulated position, managed the same way in paper trading and in back-tests.

Two lots. At target 1 one lot is sold and the stop on the other moves to the entry price. When a bar touches both the
stop and a target we assume the stop came first, because the bar cannot say.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from .charges import charges


@dataclass(slots=True)
class Event:
    ts: datetime
    kind: str  # FILLED / T1 / T2 / STOP / BREAKEVEN / INVALIDATED / TIME / SQUARE_OFF
    price: float


@dataclass(slots=True)
class PaperTrade:
    entry: float
    stop: float
    target1: float
    target2: float
    lot_size: int
    exchange: str
    opened: datetime
    slip_pct: float = 0.0  # extra cost on market exits, percent of premium
    lots_left: int = 2
    exits: list[tuple[int, float]] = field(default_factory=list)  # (lots, price)
    events: list[Event] = field(default_factory=list)
    high: float = 0.0
    low: float = 0.0
    closed: datetime | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        self.high = self.low = self.entry
        self.events.append(Event(self.opened, "FILLED", self.entry))

    # -- internal
    def _sell(self, ts: datetime, lots: int, px: float, kind: str) -> None:
        px = max(px, 0.05)
        self.exits.append((lots, px))
        self.lots_left -= lots
        self.events.append(Event(ts, kind, px))
        if self.lots_left == 0:
            self.closed, self.reason = ts, kind

    def _market(self, px: float) -> float:
        return px * (1 - self.slip_pct / 100)

    def _targets(self, ts: datetime, reach: float, opened_at: float) -> None:
        if self.lots_left == 2 and reach >= self.target1:
            self._sell(ts, 1, max(self.target1, opened_at), "T1")
            self.stop = max(self.stop, self.entry)
        if self.lots_left == 1 and reach >= self.target2:
            self._sell(ts, 1, max(self.target2, opened_at), "T2")

    # -- inputs
    def on_bar(self, ts: datetime, o: float, h: float, low: float, c: float) -> None:
        if self.closed:
            return
        self.high, self.low = max(self.high, h), min(self.low, low)
        if low <= self.stop:
            kind = "BREAKEVEN" if self.lots_left == 1 else "STOP"
            self._sell(ts, self.lots_left, self._market(min(o, self.stop)), kind)
            return
        self._targets(ts, h, o)

    def on_tick(self, ts: datetime, ltp: float, bid: float | None = None) -> None:
        if self.closed:
            return
        self.high, self.low = max(self.high, ltp), min(self.low, ltp)
        if ltp <= self.stop:
            kind = "BREAKEVEN" if self.lots_left == 1 else "STOP"
            self._sell(ts, self.lots_left, min(bid or ltp, self.stop), kind)
            return
        self._targets(ts, ltp, 0.0)

    def close(self, ts: datetime, px: float, kind: str) -> None:
        if not self.closed:
            self._sell(ts, self.lots_left, self._market(px), kind)

    # -- results
    @property
    def exit_price(self) -> float:
        n = sum(k for k, _ in self.exits)
        return sum(k * p for k, p in self.exits) / n if n else 0.0

    @property
    def points(self) -> float:
        """Average gain per unit across both lots, before charges."""
        return self.exit_price - self.entry

    def result(self, day: date) -> dict[str, float]:
        qty = self.lot_size * 2
        buy, sell = self.entry * qty, sum(k * self.lot_size * p for k, p in self.exits)
        ch = charges(day, self.exchange, buy, sell, 1 + len(self.exits))
        return {"gross": sell - buy, "charges": ch.total, "net": sell - buy - ch.total}
