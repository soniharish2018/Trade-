"""Unified market score. Missing inputs are left out and lower the confidence; they are never filled with zero."""

from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np

from ..domain import Component, Flow

DEFAULT_WEIGHTS = {"technical": 0.40, "options": 0.25, "news": 0.15, "global": 0.12, "institutional": 0.08}


def outlook_label(score: float) -> str:
    if score >= 55:
        return "Strong bullish"
    if score >= 20:
        return "Bullish"
    if score > -20:
        return "Sideways"
    if score > -55:
        return "Bearish"
    return "Strong bearish"


def fuse(components: list[Component], weights: dict[str, float] | None = None) -> dict[str, Any]:
    weights = weights or DEFAULT_WEIGHTS
    total_w = sum(weights.get(c.name, 0.0) for c in components) or 1.0
    have = [(weights.get(c.name, 0.0), c) for c in components if c.score is not None and weights.get(c.name, 0.0) > 0]
    used = sum(w for w, _ in have)
    out: dict[str, Any] = {
        "components": {
            c.name: {
                "score": None if c.score is None else round(c.score, 1),
                "weight": weights.get(c.name, 0.0),
                "reason": c.reason,
                "detail": c.detail,
            }
            for c in components
        },
        "coverage": round(used / total_w, 2),
        "missing": [c.name for c in components if c.score is None],
    }
    if used / total_w < 0.35:
        return out | {"overall": None, "outlook": "Not enough data", "confidence": 0.0}
    overall = sum(w * (c.score or 0.0) for w, c in have) / used
    sign = np.sign(overall)
    agree = sum(w for w, c in have if np.sign(c.score or 0) == sign and abs(c.score or 0) >= 10) / used
    conf = 100 * (used / total_w) * (0.35 + 0.45 * agree + 0.20 * min(abs(overall) / 60, 1))
    return out | {
        "overall": round(float(overall), 1),
        "outlook": outlook_label(float(overall)),
        "confidence": round(float(conf), 1),
    }


def score_institutional(flows: list[Flow], today: date) -> Component:
    """FII cash flow against its own recent range, FII index-futures positioning, and DII cash flow."""
    cash = sorted((f for f in flows if f.participant == "FII" and f.segment == "CASH"), key=lambda f: f.day)
    dii = sorted((f for f in flows if f.participant == "DII" and f.segment == "CASH"), key=lambda f: f.day)
    fut = sorted((f for f in flows if f.participant == "FII" and f.segment == "INDEX_FUTURES"), key=lambda f: f.day)
    if not cash or (today - cash[-1].day).days > 5:
        return Component("institutional", None, {}, "FII/DII figures not available")
    parts: list[tuple[float, float]] = []

    def z(xs: list[Flow]) -> float:
        nets = np.array([f.net_cr for f in xs[-20:]])
        sd = nets.std() if len(nets) >= 5 else 0.0
        return float(np.clip(nets[-1] / (sd if sd > 200 else 2500.0), -2, 2)) / 2

    parts.append((0.5, z(cash)))
    if dii:
        parts.append((0.2, z(dii)))
    ls = None
    if fut and fut[-1].long_contracts and fut[-1].short_contracts:
        ls = fut[-1].long_contracts / (fut[-1].long_contracts + fut[-1].short_contracts)
        parts.append((0.3, float(np.clip((ls - 0.5) / 0.3, -1, 1))))
    score = 100 * sum(w * s for w, s in parts) / sum(w for w, _ in parts)
    detail: dict[str, Any] = {
        "date": cash[-1].day.isoformat(),
        "fii_cash_net_cr": round(cash[-1].net_cr, 1),
        "dii_cash_net_cr": round(dii[-1].net_cr, 1) if dii else None,
        "fii_index_futures_long_pct": None if ls is None else round(100 * ls, 1),
        "fii_5d_net_cr": round(sum(f.net_cr for f in cash[-5:]), 1),
    }
    verb = "bought" if cash[-1].net_cr >= 0 else "sold"
    reason = f"FIIs {verb} ₹{abs(cash[-1].net_cr):,.0f} cr net on {cash[-1].day:%d %b}"
    if ls is not None:
        reason += f"; {100 * ls:.0f}% long in index futures"
    return Component("institutional", score, detail, reason)
