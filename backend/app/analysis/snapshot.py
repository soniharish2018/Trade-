"""Everything known about one index at one moment. Rebuilt every few seconds; the models and the app both read it."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import numpy as np

from ..clock import ist_day
from ..domain import INDICES, Component, DataStatus, IndexCode, Tick, idx_key
from ..hub import Hub, data_status
from ..ingest.candles import SeriesStore
from ..signals.setup import Setup, SetupInput, find_setup
from .bars import Bars, resample
from .fusion import fuse, score_institutional
from .globalmkt import score_global
from .levels import LevelMap, build_levels, level_dict
from .options import ChainView
from .technical import MultiTF, TechnicalView, read_at, thirty_day_summary


@dataclass(slots=True)
class Snapshot:
    code: IndexCode
    ts: datetime
    tick: Tick | None
    status: DataStatus
    m5: Bars  # finished five-minute bars, index prices with futures volume
    daily: Bars  # finished sessions
    mtf: MultiTF | None = None
    tech: TechnicalView | None = None
    levels: LevelMap | None = None
    view: ChainView | None = None
    components: list[Component] = field(default_factory=list)
    fused: dict[str, Any] = field(default_factory=dict)
    thirty: dict[str, Any] | None = None
    setup: Setup | None = None
    vwap: float | None = None

    @property
    def spot(self) -> float | None:
        if self.tick:
            return self.tick.ltp
        return float(self.m5.c[-1]) if len(self.m5) else None

    @property
    def atr15(self) -> float | None:
        if self.mtf is None:
            return None
        s = self.mtf.tf[15]
        i = self.mtf.index_at(15, int(self.ts.timestamp()))
        return float(s.atr[i]) if i >= 0 and np.isfinite(s.atr[i]) else None


def analyse_index(hub: Hub, store: SeriesStore, code: IndexCode, now: datetime) -> Snapshot:
    today = ist_day(now)
    tick = hub.ticks.get(idx_key(code))
    m5 = store.five(code, today).closed(now)
    daily = store.daily(idx_key(code), today)
    snap = Snapshot(code, now, tick, data_status(tick, hub.clock.phase(now), now), m5, daily)
    snap.view = hub.views.get(code)
    snap.thirty = thirty_day_summary(daily)
    if len(m5) >= 120 and len(daily) >= 20:
        snap.mtf = MultiTF.build(m5, daily)
        t = int(now.timestamp())
        snap.tech = read_at(snap.mtf, t, None)
        i5 = snap.mtf.index_at(5, t)
        v = snap.mtf.tf[5].vwap[i5] if i5 >= 0 else np.nan
        snap.vwap = float(v) if np.isfinite(v) else None
        m15 = resample(m5, 15).closed(now)
        spot = snap.spot or float(m5.c[-1])
        walls = (snap.view.call_wall, snap.view.put_wall) if snap.view else (None, None)
        snap.levels = build_levels(code.value, daily, m15, spot, walls)
    tech = snap.tech
    news = hub.news.get(code) or Component("news", None, {}, "News not processed yet")
    snap.components = [
        Component("technical", tech.score if tech else None, {"regime": tech.regime if tech else None},
                  "; ".join(tech.reasons) if tech else "Not enough price history yet"),
        Component("options", snap.view.score if snap.view else None, {}, "; ".join(snap.view.reasons[:3]) if snap.view else "Option chain not loaded"),
        news,
        score_global(code, hub.globals_, hub.clock.phase(now), now, hub.global_stats),
        score_institutional(hub.flows, today),
    ]
    snap.fused = fuse(snap.components, hub.params.weights)
    if snap.mtf and snap.levels and tech:
        comp = {c.name: c.score for c in snap.components}
        snap.setup = find_setup(SetupInput(code.value, int(now.timestamp()), snap.mtf, snap.levels, tech, hub.params,
                                           comp["news"], comp["options"], comp["global"]))
    return snap


def card(snap: Snapshot, call: dict[str, Any] | None = None) -> dict[str, Any]:
    """The index card on the dashboard."""
    t, lv, tech = snap.tick, snap.levels, snap.tech

    def px(x: Any) -> float | None:
        return None if x is None else round(float(x), 2)

    chg = t.ltp - t.prev_close if t and t.prev_close else None
    imm_s, imm_r = (lv.immediate("SUPPORT"), lv.immediate("RESISTANCE")) if lv else (None, None)
    maj_s, maj_r = (lv.major("SUPPORT"), lv.major("RESISTANCE")) if lv else (None, None)
    return {
        "code": snap.code, "name": INDICES[snap.code].name, "ltp": px(snap.spot), "change": px(chg),
        "change_pct": None if chg is None or not t or not t.prev_close else round(chg / t.prev_close * 100, 2),
        "open": px(t.open) if t else None, "high": px(t.high) if t else None, "low": px(t.low) if t else None,
        "prev_close": px(t.prev_close) if t else None, "vwap": px(snap.vwap), "status": snap.status,
        "updated_at": t.recv_ts if t else None, "trend": tech.trend if tech else None, "strength": tech.strength if tech else None,
        "regime": tech.regime if tech else None, "score": snap.fused.get("overall"), "outlook": snap.fused.get("outlook"),
        "confidence": snap.fused.get("confidence"),
        "support": px(imm_s.price) if imm_s else None, "resistance": px(imm_r.price) if imm_r else None,
        "major_support": px(maj_s.price) if maj_s else None, "major_resistance": px(maj_r.price) if maj_r else None,
        "call": call,
    }


def detail(snap: Snapshot) -> dict[str, Any]:
    """Everything on the index screen except decisions and candles, which the API adds."""
    lv = snap.levels
    return {
        "components": snap.fused.get("components", {}),
        "coverage": snap.fused.get("coverage"),
        "missing": snap.fused.get("missing", []),
        "technical": None if snap.tech is None else {
            "score": round(snap.tech.score, 1), "agreement": round(snap.tech.agreement, 2), "trend": snap.tech.trend,
            "strength": snap.tech.strength, "adx": snap.tech.adx, "regime": snap.tech.regime, "reasons": snap.tech.reasons,
            "timeframes": snap.tech.timeframes,
        },
        "levels": None if lv is None else {
            "atr15": round(lv.atr15, 2),
            "supports": [level_dict(x) for x in lv.supports[:6]],
            "resistances": [level_dict(x) for x in lv.resistances[:6]],
            "immediate_support": level_dict(lv.immediate("SUPPORT")), "immediate_resistance": level_dict(lv.immediate("RESISTANCE")),
            "major_support": level_dict(lv.major("SUPPORT")), "major_resistance": level_dict(lv.major("RESISTANCE")),
            "demand": [{f: getattr(z, f) for f in z.__slots__} for z in lv.demand],
            "supply": [{f: getattr(z, f) for f in z.__slots__} for z in lv.supply],
            "refs": {k: round(v, 2) for k, v in lv.refs.items()},
        },
        "thirty_day": snap.thirty,
        "setup": None if snap.setup is None else {
            "action": snap.setup.action, "side": snap.setup.side if snap.setup.direction else None, "confidence": snap.setup.confidence,
            "checklist": [{f: getattr(c, f) for f in c.__slots__} for c in snap.setup.checklist],
            "waiting_for": snap.setup.waiting_for, "reasons": snap.setup.reasons,
        },
    }
