"""The trader's own limits, and the checks that stand between a model's idea and the market.

Nothing here can be loosened by a model. Live modes stay locked until a person has typed in how much they are willing
to lose per trade and per day.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any

from ..domain import IndexCode

MODES = ("OFF", "PAPER", "APPROVE", "AUTO")


@dataclass(frozen=True, slots=True)
class TradingConfig:
    mode: str = "PAPER"
    risk_per_trade: float | None = None  # rupees at the stop, including costs
    max_daily_loss: float | None = None  # rupees; reaching it closes everything and stops for the day
    max_lots: int = 1
    max_trades_per_day: int = 3
    max_losses_in_a_row: int = 2
    min_confidence: float = 65.0
    indices: tuple[str, ...] = field(default_factory=lambda: tuple(i.value for i in IndexCode))
    approval_seconds: int = 90

    @property
    def live(self) -> bool:
        return self.mode in ("APPROVE", "AUTO")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TradingConfig:
        known = {f.name for f in fields(cls)}
        if set(d) - known:
            raise ValueError(f"unknown settings: {', '.join(sorted(set(d) - known))}")
        d = dict(d)
        if "indices" in d:
            d["indices"] = tuple(d["indices"])
        c = cls(**d)
        c.check()
        return c

    def check(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        if self.live and not (self.risk_per_trade and self.max_daily_loss):
            raise ValueError("Set your maximum loss per trade and per day before trading live")
        for name in ("risk_per_trade", "max_daily_loss"):
            v = getattr(self, name)
            if v is not None and not 100 <= v <= 10_000_000:
                raise ValueError(f"{name.replace('_', ' ')} must be between ₹100 and ₹1 crore")
        if self.risk_per_trade and self.max_daily_loss and self.risk_per_trade > self.max_daily_loss:
            raise ValueError("Loss per trade cannot be larger than the loss per day")
        if not 1 <= self.max_lots <= 50:
            raise ValueError("lots must be between 1 and 50")
        if not 1 <= self.max_trades_per_day <= 10 or not 1 <= self.max_losses_in_a_row <= 5:
            raise ValueError("trades per day must be 1-10 and losses in a row 1-5")
        if not 50 <= self.min_confidence <= 95:
            raise ValueError("minimum confidence must be between 50 and 95")
        if not 30 <= self.approval_seconds <= 300:
            raise ValueError("approval time must be between 30 and 300 seconds")
        if not self.indices or set(self.indices) - {i.value for i in IndexCode}:
            raise ValueError("pick at least one of NIFTY, SENSEX and BANKNIFTY")


@dataclass(slots=True)
class DayRecord:
    """Today's desk trades in the current mode."""

    opened: int = 0
    active: int = 0
    realised: float = 0.0
    unrealised: float = 0.0
    losses_in_a_row: int = 0
    active_indices: frozenset[str] = frozenset()

    @property
    def total(self) -> float:
        return self.realised + self.unrealised


def blocked(cfg: TradingConfig, day: DayRecord, index: str) -> str | None:
    """Why no new trade may be opened now, or None."""
    if cfg.mode == "OFF":
        return "Trading is switched off"
    if index not in cfg.indices:
        return f"{index} is switched off in settings"
    if day.active:
        return "Another trade is already open"  # one at a time: the three indices move together
    if cfg.max_daily_loss and day.total <= -cfg.max_daily_loss:
        return f"Daily loss limit of ₹{cfg.max_daily_loss:,.0f} reached"
    if day.opened >= cfg.max_trades_per_day:
        return f"{cfg.max_trades_per_day} trades already taken today"
    if day.losses_in_a_row >= cfg.max_losses_in_a_row:
        return f"{day.losses_in_a_row} losing trades in a row today"
    return None


def size(cfg: TradingConfig, day: DayRecord, risk_per_lot: float, cost_per_lot: float, funds: float) -> tuple[int, str | None]:
    """Lots to buy. The day's remaining loss allowance counts as well as the per-trade limit."""
    if risk_per_lot <= 0:
        return 0, "Risk per lot could not be worked out"
    lots = cfg.max_lots
    if cfg.risk_per_trade:
        lots = min(lots, int(cfg.risk_per_trade // risk_per_lot))
        if lots < 1:
            return 0, f"One lot risks ₹{risk_per_lot:,.0f}, more than your ₹{cfg.risk_per_trade:,.0f} per trade"
    if cfg.max_daily_loss:
        left = cfg.max_daily_loss + day.total
        lots = min(lots, int(left // risk_per_lot))
        if lots < 1:
            return 0, f"One lot risks ₹{risk_per_lot:,.0f}, more than the ₹{max(left, 0):,.0f} left in today's loss limit"
    lots = min(lots, int(funds * 0.98 // cost_per_lot)) if cost_per_lot > 0 else 0
    if lots < 1:
        return 0, f"Not enough funds: one lot costs ₹{cost_per_lot:,.0f}, available ₹{funds:,.0f}"
    return lots, None
