"""Shared domain types. Everything that crosses a module boundary is defined here."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def utcnow() -> datetime:
    return datetime.now(UTC)


class IndexCode(StrEnum):
    NIFTY = "NIFTY"
    SENSEX = "SENSEX"
    BANKNIFTY = "BANKNIFTY"


class DataStatus(StrEnum):
    """What the number on screen is worth right now."""

    LIVE = "LIVE"
    DELAYED = "DELAYED"
    CLOSED = "CLOSED"  # market shut; value is the last one of the session
    UNAVAILABLE = "UNAVAILABLE"


class Phase(StrEnum):
    PRE_MARKET = "PRE_MARKET"
    PRE_OPEN = "PRE_OPEN"
    OPEN = "OPEN"
    CLOSING_AUCTION = "CLOSING_AUCTION"  # index stocks in auction, F&O still trading
    CLOSED = "CLOSED"
    HOLIDAY = "HOLIDAY"


class Regime(StrEnum):
    STRONG_BULLISH = "STRONG_BULLISH"
    WEAK_BULLISH = "WEAK_BULLISH"
    STRONG_BEARISH = "STRONG_BEARISH"
    WEAK_BEARISH = "WEAK_BEARISH"
    SIDEWAYS = "SIDEWAYS"
    BREAKOUT = "BREAKOUT"
    BREAKDOWN = "BREAKDOWN"
    REVERSAL = "REVERSAL"


class Action(StrEnum):
    BUY_CE = "BUY_CE"
    BUY_PE = "BUY_PE"
    WAIT = "WAIT"
    NO_TRADE = "NO_TRADE"


class Trend(StrEnum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    SIDEWAYS = "SIDEWAYS"


@dataclass(frozen=True, slots=True)
class IndexSpec:
    code: IndexCode
    name: str
    exchange: str  # NSE / BSE
    upstox_key: str
    kite_symbol: str
    kite_name: str  # `name` column in Kite's instrument master
    kite_fno_exchange: str
    groww_underlying: str


INDICES: dict[IndexCode, IndexSpec] = {
    IndexCode.NIFTY: IndexSpec(
        IndexCode.NIFTY, "NIFTY 50", "NSE", "NSE_INDEX|Nifty 50", "NSE:NIFTY 50", "NIFTY", "NFO", "NIFTY"
    ),
    IndexCode.SENSEX: IndexSpec(
        IndexCode.SENSEX, "SENSEX", "BSE", "BSE_INDEX|SENSEX", "BSE:SENSEX", "SENSEX", "BFO", "SENSEX"
    ),
    IndexCode.BANKNIFTY: IndexSpec(
        IndexCode.BANKNIFTY, "BANK NIFTY", "NSE", "NSE_INDEX|Nifty Bank", "NSE:NIFTY BANK", "BANKNIFTY", "NFO", "BANKNIFTY"
    ),
}

VIX_UPSTOX_KEY = "NSE_INDEX|India VIX"
VIX_KITE_SYMBOL = "NSE:INDIA VIX"
VIX_KEY = "IDX:INDIAVIX"


def idx_key(code: IndexCode | str) -> str:
    return f"IDX:{code}"


def fut_key(code: IndexCode | str) -> str:
    """Near-month future. One live key per index; the contract behind it rolls."""
    return f"FUT:{code}"


def opt_key(code: IndexCode | str, expiry: date, strike: float, side: str) -> str:
    return f"OPT:{code}:{expiry.isoformat()}:{strike:g}:{side}"


@dataclass(slots=True)
class Tick:
    key: str
    ts: datetime
    ltp: float
    source: str
    prev_close: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    volume: int | None = None  # cumulative for the day
    oi: float | None = None
    atp: float | None = None  # exchange average traded price
    bid: float | None = None
    ask: float | None = None
    bid_qty: int | None = None
    ask_qty: int | None = None
    iv: float | None = None  # percent
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    recv_ts: datetime = field(default_factory=lambda: utcnow())


@dataclass(slots=True)
class Candle:
    ts: datetime  # bar open, UTC
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    oi: float | None = None


@dataclass(frozen=True, slots=True)
class Contract:
    index: IndexCode
    kind: str  # FUT / CE / PE
    expiry: date
    strike: float | None
    lot_size: int
    tick_size: float
    provider: str
    provider_key: str
    symbol: str


@dataclass(slots=True)
class OptionQuote:
    strike: float
    side: str  # CE / PE
    ltp: float | None = None
    bid: float | None = None
    ask: float | None = None
    bid_qty: int | None = None
    ask_qty: int | None = None
    volume: int | None = None
    oi: float | None = None
    prev_oi: float | None = None
    close: float | None = None  # previous close of the premium
    iv: float | None = None  # percent
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None  # per day
    vega: float | None = None  # per IV point
    provider_key: str | None = None
    symbol: str | None = None
    ts: datetime | None = None

    @property
    def oi_change(self) -> float | None:
        return None if self.oi is None or self.prev_oi is None else self.oi - self.prev_oi

    @property
    def spread_pct(self) -> float | None:
        if not self.bid or not self.ask or self.ask < self.bid:
            return None
        mid = (self.bid + self.ask) / 2
        return (self.ask - self.bid) / mid * 100 if mid > 0 else None


@dataclass(slots=True)
class OptionChain:
    index: IndexCode
    expiry: date
    spot: float
    ts: datetime
    source: str
    lot_size: int
    quotes: list[OptionQuote]
    future: float | None = None

    def strikes(self) -> list[float]:
        return sorted({q.strike for q in self.quotes})

    def get(self, strike: float, side: str) -> OptionQuote | None:
        for q in self.quotes:
            if q.strike == strike and q.side == side:
                return q
        return None

    def atm(self) -> float | None:
        ks = self.strikes()
        ref = self.future or self.spot
        return min(ks, key=lambda k: abs(k - ref)) if ks else None


@dataclass(slots=True)
class GlobalQuote:
    code: str
    name: str
    group: str
    last: float
    prev_close: float | None
    ts: datetime
    source: str
    latency_s: int = 0

    @property
    def change_pct(self) -> float | None:
        if not self.prev_close:
            return None
        return (self.last - self.prev_close) / self.prev_close * 100


@dataclass(slots=True)
class Flow:
    day: date
    participant: str  # FII / DII
    segment: str  # CASH / INDEX_FUTURES / INDEX_OPTIONS
    buy_cr: float
    sell_cr: float
    long_contracts: float | None = None
    short_contracts: float | None = None
    source: str = ""

    @property
    def net_cr(self) -> float:
        return self.buy_cr - self.sell_cr


@dataclass(slots=True)
class Component:
    """One input to the unified score. `score` is None when the input is not available."""

    name: str
    score: float | None
    detail: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
