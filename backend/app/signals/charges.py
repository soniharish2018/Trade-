"""What a round trip in index options really costs. Rates are looked up by trade date.

Sources (checked December 2026): Zerodha's charge list and the NSE circular on STT rates from 1 April 2026.
Periods before October 2024 are approximate and matter only to long back-tests.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class Rates:
    since: date
    stt_sell: float  # on sell premium
    txn_nse: float  # on premium, both sides, investor-protection levy included
    txn_bse: float  # SENSEX options
    stamp_buy: float = 0.00003
    sebi: float = 0.000001  # ₹10 per crore
    gst: float = 0.18  # on brokerage + exchange + SEBI charges
    brokerage: float = 20.0  # per executed order


RATES = [
    Rates(date(2026, 4, 1), 0.0015, 0.0003553, 0.000325),
    Rates(date(2024, 10, 1), 0.0010, 0.0003553, 0.000325),
    Rates(date(2023, 4, 1), 0.000625, 0.000500, 0.000495),
    Rates(date(2000, 1, 1), 0.000500, 0.000530, 0.000495),
]


def rates_on(day: date) -> Rates:
    return next(r for r in RATES if day >= r.since)


@dataclass(frozen=True, slots=True)
class Charges:
    brokerage: float
    stt: float
    exchange: float
    sebi: float
    stamp: float
    gst: float

    @property
    def total(self) -> float:
        return self.brokerage + self.stt + self.exchange + self.sebi + self.stamp + self.gst


def charges(day: date, exchange: str, buy_value: float, sell_value: float, orders: int) -> Charges:
    r = rates_on(day)
    turnover = buy_value + sell_value
    brokerage = r.brokerage * orders
    txn = turnover * (r.txn_bse if exchange == "BSE" else r.txn_nse)
    sebi = turnover * r.sebi
    return Charges(
        brokerage=brokerage,
        stt=sell_value * r.stt_sell,
        exchange=txn,
        sebi=sebi,
        stamp=buy_value * r.stamp_buy,
        gst=r.gst * (brokerage + txn + sebi),
    )


def round_trip_per_unit(premium: float, lot: int, expiry: date, side: str, exchange: str, day: date, lots: int = 2) -> float:
    """Charges per unit for the standard two-lot trade (one buy order, two sell orders)."""
    qty = lot * lots
    return charges(day, exchange, premium * qty, premium * qty, 3).total / qty
