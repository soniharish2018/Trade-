"""Every number the strategy uses, in one versioned object. Changing any of them makes a new version, and a new
version starts unvalidated: old back-test results never vouch for new settings."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field, fields
from datetime import time
from typing import Any

import orjson

from ..analysis.fusion import DEFAULT_WEIGHTS


@dataclass(frozen=True, slots=True)
class StrategyParams:
    name: str = "level-breakout"
    # Unified score
    weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    # Clock (IST)
    entry_from: str = "09:30"
    entry_to: str = "14:30"
    square_off: str = "15:05"
    # Breakout
    min_level_strength: float = 40.0
    breakout_lookback: int = 6  # 5-minute bars
    breakout_buffer_atr: float = 0.10  # of 15m ATR
    max_chase_atr: float = 0.80
    min_relative_volume: float = 1.30
    vwap_bars: int = 3
    rsi_low: float = 53.0  # mirrored for PE: 100 - x
    rsi_high: float = 78.0
    min_structure_score: float = 20.0
    # Conflicts that block a trade
    news_veto: float = 25.0
    options_veto: float = 20.0
    global_veto: float = 45.0
    max_vix: float = 28.0
    # Trade plan
    stop_buffer_atr: float = 0.25
    min_stop_atr: float = 0.60
    max_stop_atr: float = 1.20
    target1_r: float = 1.5
    target2_r: float = 2.5
    min_room_r: float = 1.2
    min_risk_reward: float = 1.30  # premium terms, after costs, to target 1
    min_confidence: float = 45.0
    # Contract
    delta_target: float = 0.55
    delta_min: float = 0.42
    delta_max: float = 0.72
    max_spread_pct: float = 1.5
    min_oi_lots: int = 300
    min_volume_lots: int = 500
    min_premium: float = 15.0
    # Expiry: sessions that must remain after today. Weeklies need 1, monthlies need 3.
    min_sessions_weekly: int = 1
    min_sessions_monthly: int = 3
    # Discipline
    max_trades_per_day: int = 3
    max_losses_per_day: int = 2
    cooldown_minutes: int = 30
    max_hold_minutes: int = 150
    event_before_min: int = 30
    event_after_min: int = 15

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> StrategyParams:
        known = {f.name for f in fields(cls)}
        unknown = set(d) - known
        if unknown:
            raise ValueError(f"unknown parameters: {', '.join(sorted(unknown))}")
        p = cls(**d)
        p.check()
        return p

    @property
    def version(self) -> str:
        body = orjson.dumps(self.as_dict(), option=orjson.OPT_SORT_KEYS)
        return f"{self.name}-{hashlib.sha256(body).hexdigest()[:8]}"

    def clock(self, which: str) -> time:
        return time.fromisoformat(getattr(self, which))

    def check(self) -> None:
        """Refuse settings that would break the risk rules, whoever types them in."""
        if any(w < 0 for w in self.weights.values()) or sum(self.weights.values()) <= 0:
            raise ValueError("weights must be zero or more, with at least one above zero")
        if set(self.weights) - set(DEFAULT_WEIGHTS):
            raise ValueError(f"weights may only name {', '.join(DEFAULT_WEIGHTS)}")
        if not 0 < self.min_stop_atr <= self.max_stop_atr:
            raise ValueError("stop limits are the wrong way round")
        if not self.min_risk_reward >= 1.0:
            raise ValueError("risk-reward below 1.0 is not allowed")
        if not 0 < self.target1_r < self.target2_r:
            raise ValueError("target 2 must be beyond target 1")
        if not self.clock("entry_from") < self.clock("entry_to") < self.clock("square_off"):
            raise ValueError("entry window and square-off are out of order")
        if self.clock("square_off") > time(15, 10):
            raise ValueError("square-off must be 15:10 or earlier: index stocks enter the closing auction at 15:15")
        if not 0 < self.delta_min < self.delta_target < self.delta_max < 1:
            raise ValueError("delta range is out of order")
        if self.max_trades_per_day < 1 or self.max_losses_per_day < 1:
            raise ValueError("daily limits must be at least 1")


DEFAULT_PARAMS = StrategyParams()
