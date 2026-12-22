"""Exchange session clock.

Timings changed on 3 August 2026: stocks with F&O contracts (which is nearly all of the weight of
NIFTY, BANK NIFTY and SENSEX) stop continuous trading at 15:15 and go into a closing auction that
ends at 15:35, while index futures and options trade until 15:40. Between 15:15 and 15:40 the spot
index is therefore not a live price even though options still trade. Everything that depends on the
time of day asks this module, for the date in question, so back-tests use the timings of that day.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from .domain import IST, Phase

CLOSING_AUCTION_FROM = date(2026, 8, 3)


@dataclass(frozen=True, slots=True)
class SessionTimes:
    pre_open: time
    open: time
    cash_end: time  # end of continuous trading in index stocks
    auction_end: time
    fno_end: time


OLD = SessionTimes(time(9, 0), time(9, 15), time(15, 30), time(15, 30), time(15, 30))
NEW = SessionTimes(time(9, 0), time(9, 15), time(15, 15), time(15, 35), time(15, 40))


def session_times(day: date) -> SessionTimes:
    return NEW if day >= CLOSING_AUCTION_FROM else OLD


# NSE/BSE circulars. The calendar task replaces these from the exchange calendar when it can.
STATIC_HOLIDAYS: dict[date, str] = {
    date(2026, 12, 25): "Christmas",
    date(2027, 1, 26): "Republic Day",
    date(2027, 3, 10): "Id-ul-Fitr",
    date(2027, 3, 22): "Holi",
    date(2027, 3, 26): "Good Friday",
    date(2027, 4, 14): "Dr. Ambedkar Jayanti",
    date(2027, 4, 15): "Ram Navami",
    date(2027, 4, 19): "Mahavir Jayanti",
    date(2027, 5, 17): "Bakri Id",
    date(2027, 6, 16): "Muharram",
    date(2027, 10, 29): "Diwali Laxmi Pujan (Muhurat session only)",
}


class MarketClock:
    def __init__(self, holidays: dict[date, str] | None = None):
        self.holidays: dict[date, str] = dict(STATIC_HOLIDAYS if holidays is None else holidays)
        # Special sessions (Muhurat, Budget weekend): date -> (open, close) in IST.
        self.special: dict[date, tuple[time, time]] = {}

    def is_trading_day(self, day: date) -> bool:
        if day in self.special:
            return True
        return day.weekday() < 5 and day not in self.holidays

    def times(self, day: date) -> SessionTimes:
        if day in self.special:
            o, c = self.special[day]
            return SessionTimes(o, o, c, c, c)
        return session_times(day)

    def phase(self, now: datetime) -> Phase:
        local = now.astimezone(IST)
        day, t = local.date(), local.time()
        if not self.is_trading_day(day):
            return Phase.HOLIDAY
        s = self.times(day)
        if t < s.pre_open:
            return Phase.PRE_MARKET
        if t < s.open:
            return Phase.PRE_OPEN
        if t < s.cash_end:
            return Phase.OPEN
        if t < s.fno_end:
            return Phase.CLOSING_AUCTION
        return Phase.CLOSED

    def is_index_live(self, now: datetime) -> bool:
        return self.phase(now) is Phase.OPEN

    def is_fno_live(self, now: datetime) -> bool:
        return self.phase(now) in (Phase.OPEN, Phase.CLOSING_AUCTION)

    def previous_trading_day(self, day: date) -> date:
        d = day - timedelta(days=1)
        while not self.is_trading_day(d):
            d -= timedelta(days=1)
        return d

    def next_trading_day(self, day: date) -> date:
        d = day + timedelta(days=1)
        while not self.is_trading_day(d):
            d += timedelta(days=1)
        return d

    def next_open(self, now: datetime) -> datetime:
        local = now.astimezone(IST)
        day = local.date()
        if not (self.is_trading_day(day) and local.time() < self.times(day).open):
            day = self.next_trading_day(day)
        return datetime.combine(day, self.times(day).open, IST).astimezone(UTC)


def expiry_datetime(expiry: date) -> datetime:
    """When an option stops trading, UTC."""
    return datetime.combine(expiry, session_times(expiry).fno_end, IST).astimezone(UTC)


def ist_day(ts: datetime) -> date:
    return ts.astimezone(IST).date()
