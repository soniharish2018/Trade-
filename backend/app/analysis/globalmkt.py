"""How overseas markets, currency, commodities and volatility lean for Indian indices.

Each move is measured in units of that market's own normal daily move, so a 1% day in the S&P and a 1% day in crude
are not treated alike. Direction and weight start from fixed priors; once 40+ days of history exist, the measured
correlation with NIFTY scales each weight, so an input that has stopped mattering fades out.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import numpy as np

from ..domain import Component, GlobalQuote, IndexCode, Phase


@dataclass(frozen=True, slots=True)
class Prior:
    sign: int
    pre: float  # weight before the open
    live: float  # weight during the session
    daily_vol: float  # normal daily move, percent, until measured
    lag: int  # 1 when the market closes after India: its previous session leads our next one
    why: str


PRIORS: dict[str, Prior] = {
    "GIFTNIFTY": Prior(+1, 0.32, 0.00, 0.7, 0, "NIFTY futures traded overnight"),
    "SPX": Prior(+1, 0.14, 0.12, 0.9, 1, "US risk appetite"),
    "NASDAQ": Prior(+1, 0.08, 0.10, 1.2, 1, "Technology, moves Indian IT"),
    "DOW": Prior(+1, 0.05, 0.04, 0.8, 1, "US risk appetite"),
    "NIKKEI": Prior(+1, 0.06, 0.12, 1.2, 0, "Trades alongside India"),
    "HANGSENG": Prior(+1, 0.05, 0.12, 1.4, 0, "Trades alongside India"),
    "SHANGHAI": Prior(+1, 0.02, 0.05, 0.9, 0, "Trades alongside India"),
    "DAX": Prior(+1, 0.03, 0.08, 0.9, 0, "Opens in the Indian afternoon"),
    "FTSE": Prior(+1, 0.02, 0.04, 0.7, 0, "Opens in the Indian afternoon"),
    "USVIX": Prior(-1, 0.05, 0.05, 7.0, 1, "Global fear"),
    "INDIAVIX": Prior(-1, 0.04, 0.10, 5.0, 0, "Fear priced into NIFTY options"),
    "USDINR": Prior(-1, 0.05, 0.07, 0.25, 0, "A weaker rupee goes with foreign selling"),
    "BRENT": Prior(-1, 0.06, 0.07, 1.9, 0, "India imports most of its oil"),
    "CRUDE": Prior(-1, 0.06, 0.07, 1.9, 0, "India imports most of its oil"),
    "GOLD": Prior(-1, 0.01, 0.01, 0.9, 0, "Safe-haven demand"),
    "US10Y": Prior(-1, 0.04, 0.04, 1.5, 1, "Higher US yields pull money out"),
}
# Bank Nifty reacts less to US technology.
INDEX_TILT: dict[IndexCode, dict[str, float]] = {
    IndexCode.BANKNIFTY: {"NASDAQ": 0.4, "USDINR": 1.3, "US10Y": 1.3},
}


def measured(history: dict[str, list[tuple[date, float]]], nifty: list[tuple[date, float]]) -> dict[str, dict[str, float]]:
    """Correlation with NIFTY's daily return and own daily volatility, over the last 90 common days."""
    out: dict[str, dict[str, float]] = {}
    base = _returns(nifty)
    days = sorted(base)
    for code, series in history.items():
        r = _returns(series)
        if len(r) < 20:
            continue
        lag = PRIORS[code].lag if code in PRIORS else 0
        rd = sorted(r)
        xs, ys = [], []
        for d in days[-90:]:
            prior_days = [x for x in rd if (x < d if lag else x <= d)]
            if prior_days and (d - prior_days[-1]).days <= 4:
                xs.append(r[prior_days[-1]])
                ys.append(base[d])
        info = {"daily_vol": float(np.std(list(r.values())[-60:], ddof=1)), "days": float(len(xs))}
        if len(xs) >= 40 and np.std(xs) > 0 and np.std(ys) > 0:
            info["correlation"] = float(np.corrcoef(xs, ys)[0, 1])
        out[code] = info
    return out


def _returns(s: list[tuple[date, float]]) -> dict[date, float]:
    s = sorted(s)
    return {s[i][0]: (s[i][1] / s[i - 1][1] - 1) * 100 for i in range(1, len(s)) if s[i - 1][1]}


def score_global(
    index: IndexCode,
    quotes: list[GlobalQuote],
    phase: Phase,
    now: datetime,
    stats: dict[str, dict[str, float]] | None = None,
) -> Component:
    stats = stats or {}
    live = phase in (Phase.OPEN, Phase.CLOSING_AUCTION)
    num = den = 0.0
    items: list[dict[str, Any]] = []
    seen_oil = False
    for q in quotes:
        p = PRIORS.get(q.code)
        chg = q.change_pct
        if p is None or chg is None:
            continue
        if q.code in ("BRENT", "CRUDE"):
            if seen_oil:
                continue
            seen_oil = True
        age_h = (now - q.ts).total_seconds() / 3600
        if age_h > 96:  # allow a long weekend, nothing older
            continue
        st = stats.get(q.code, {})
        vol = max(st.get("daily_vol") or p.daily_vol, 0.05)
        w = (p.live if live else p.pre) * INDEX_TILT.get(index, {}).get(q.code, 1.0)
        corr = st.get("correlation")
        if corr is not None:
            w *= min(1.6, max(0.0, corr * p.sign) / 0.35) if abs(corr) > 0.05 else 0.3
        z = float(np.clip(chg / vol, -2.5, 2.5)) / 2.5
        s = p.sign * z
        num += w * s
        den += w
        items.append(
            {
                "code": q.code,
                "name": q.name,
                "change_pct": round(chg, 2),
                "effect": round(100 * s),
                "weight": round(w, 3),
                "correlation": None if corr is None else round(corr, 2),
                "why": p.why,
            }
        )
    if den < 0.15:
        return Component("global", None, {"items": items}, "Global quotes not available")
    items.sort(key=lambda x: -abs(x["effect"] * x["weight"]))
    score = 100 * num / den
    lead = [f"{x['name']} {x['change_pct']:+.2f}%" for x in items[:3]]
    word = "supportive" if score >= 15 else "negative" if score <= -15 else "neutral"
    return Component("global", score, {"items": items, "stance": word}, f"Global cues are {word}: " + ", ".join(lead))
