"""From assessed stories to one news score per index.

Each story's weight falls with age, with how much of the move has already happened, and with how poorly confirmed it is.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from ..analysis.bars import Bars
from ..domain import Component, IndexCode

HALF_LIFE_H = {"INTRADAY": 3.0, "SHORT_TERM": 14.0, "POSITIONAL": 48.0}
NOVELTY = {"NEW": 1.0, "PARTLY": 0.6, "LIKELY_PRICED_IN": 0.2, "UNKNOWN": 0.7}


def verification(sources: int, official: bool) -> str:
    if official:
        return "OFFICIAL"
    return "CONFIRMED" if sources >= 2 else "SINGLE_SOURCE"


def trust(sources: int, official: bool, reliability: float, impact: int) -> float:
    """A big claim carried by one outlet counts for less than half until someone else confirms it."""
    if official:
        return 1.0
    base = {1: 0.60, 2: 0.85}.get(sources, 1.0)
    if sources == 1 and abs(impact) >= 50:
        base = 0.45
    return base * reliability


def priced_in(published: datetime, impact: int, bars: Bars, daily_atr: float | None, now: datetime) -> tuple[str, dict[str, Any]]:
    """Compare the index's move since publication with the move the impact score implies.

    `bars` are 1- or 5-minute index bars. An impact of 100 is taken as one average daily range."""
    if abs(impact) < 10 or len(bars) < 10 or not daily_atr:
        return "UNKNOWN", {}
    pub = int(published.timestamp())
    i = int(np.searchsorted(bars.close_ts, pub, side="right")) - 1
    if i < 0:
        return "UNKNOWN", {}
    ref = float(bars.c[i])  # last price before the story
    after = len(bars) - 1 - i
    if after == 0:
        return "NEW", {"traded_minutes_since": 0}
    last = float(bars.c[-1])
    expected = abs(impact) / 100 * daily_atr
    ratio = math.copysign(1, impact) * (last - ref) / expected
    traded = after * bars.minutes
    detail = {
        "reference_price": round(ref, 2), "price_now": round(last, 2), "move": round(last - ref, 2),
        "expected_move": round(math.copysign(expected, impact), 1), "share_done": round(ratio, 2), "traded_minutes_since": traded,
    }
    if ratio >= 0.8 or traded >= 375:
        return "LIKELY_PRICED_IN", detail
    if ratio >= 0.3 or traded >= 180:
        return "PARTLY", detail
    return "NEW", detail


def score_news(index: IndexCode, stories: list[dict[str, Any]], now: datetime, feeds_ok: bool) -> Component:
    """`stories` rows need: impact_by_index, horizon, category, published_at, source_count, official, reliability,
    priced_in, headline."""
    if not feeds_ok:
        return Component("news", None, {}, "News feeds are not reachable")
    by_cat: dict[str, float] = {}
    lead: list[tuple[float, str]] = []
    n = 0
    for s in stories:
        imp = int((s["impact_by_index"] or {}).get(index.value, 0))
        if abs(imp) < 5:
            continue
        age_h = max(0.0, (now - s["published_at"]) / timedelta(hours=1))
        w = 0.5 ** (age_h / HALF_LIFE_H[s["horizon"]]) * NOVELTY[s["priced_in"]]
        w *= trust(s["source_count"], s["official"], s["reliability"], imp)
        if w < 0.03:
            continue
        n += 1
        v = w * imp / 100
        by_cat[s["category"]] = by_cat.get(s["category"], 0.0) + v
        lead.append((v, s["headline"]))
    # Ten stories on one theme are still one theme.
    total = sum(max(-0.7, min(0.7, v)) for v in by_cat.values())
    score = 100 * math.tanh(total / 0.9)
    lead.sort(key=lambda x: -abs(x[0]))
    detail = {"stories": n, "drivers": [{"headline": h, "effect": round(100 * v)} for v, h in lead[:3]],
              "by_category": {k: round(100 * v) for k, v in sorted(by_cat.items(), key=lambda kv: -abs(kv[1]))}}
    reason = "No market-moving news in play" if not lead else f"Led by: {lead[0][1]}"
    return Component("news", score, detail, reason)
