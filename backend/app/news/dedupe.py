"""Group reports of the same event. Ten outlets carrying one story is one event with ten confirmations, not ten."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

WORD = re.compile(r"q[1-4]\b|fy\d{2,4}\b|[a-z]+|\d+(?:\.\d+)?")
STOP = set(
    "a an the and or of to in on for at by with from as is are was were be been it its this that these those has have had will "
    "would may can could after before over under up down new says said live updates update today news latest check here know why how "
    "what when which who amid vs per cent percent share shares stock stocks market markets india indian rs crore lakh".split()
)
SYNONYM = {
    "hikes": "raise", "hike": "raise", "raises": "raise", "raised": "raise", "increases": "raise", "increase": "raise", "hiked": "raise",
    "cuts": "cut", "slashes": "cut", "slash": "cut", "lowers": "cut", "reduces": "cut", "reduced": "cut", "lowered": "cut",
    "falls": "fall", "fell": "fall", "drops": "fall", "drop": "fall", "slips": "fall", "slumps": "fall", "tumbles": "fall", "declines": "fall",
    "rises": "rise", "rose": "rise", "jumps": "rise", "gains": "rise", "surges": "rise", "climbs": "rise", "soars": "rise", "rallies": "rise",
    "keeps": "hold", "holds": "hold", "unchanged": "hold", "maintains": "hold", "retains": "hold",
    "fiis": "fii", "fpis": "fii", "fpi": "fii", "offload": "sell", "sold": "sell", "sells": "sell", "bought": "buy", "buys": "buy",
}
PHRASES = [
    (re.compile(p), r)
    for p, r in [
        (r"\bbasis points?\b", "bps"), (r"\breserve bank(?: of india)?\b", "rbi"), (r"\b(?:us )?federal reserve\b", "fed"),
        (r"\bforeign (?:portfolio |institutional )?(?:investors?|funds?)\b", "fii"), (r"(\d),(\d)", r"\1\2"), (r"\boil prices?\b", "crude"),
        (r"\bcrude oil\b", "crude"), (r"\bnet profit\b", "profit"),
    ]
]
# Headlines that name different subjects, or opposite actions, are different stories however alike the wording.
SUBJECTS = set("rbi fed ecb boj boe pboc sebi opec hdfc icici axis kotak sbi reliance infosys tcs wipro hcl airtel itc larsen adani "
               "tata maruti bajaj sensex nifty rupee crude gold china japan us uk russia ukraine iran israel pakistan".split())
OPPOSITE = [{"raise", "cut"}, {"raise", "hold"}, {"cut", "hold"}, {"rise", "fall"}, {"buy", "sell"}, {"inflow", "outflow"}]
RESULTS = {"q1", "q2", "q3", "q4", "profit", "revenue", "result", "earning"}


def tokens(title: str) -> list[str]:
    out = []
    text = title.lower()
    for rx, rep in PHRASES:
        text = rx.sub(rep, text)
    for w in WORD.findall(text):
        w = SYNONYM.get(w, w)
        if w in STOP or (len(w) < 2 and not w.isdigit()):
            continue
        out.append(w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w)
    return out


def similarity(a: list[str], b: list[str], idf: dict[str, float] | None = None) -> float:
    """Weighted cosine on title words. Rare words count for more, and different numbers count against."""
    ca, cb = Counter(a), Counter(b)
    if not ca or not cb:
        return 0.0

    def w(t: str) -> float:
        base = (idf or {}).get(t, 1.0)
        return base * (1.3 if t[0].isdigit() else 1.0)

    dot = sum(ca[t] * cb[t] * w(t) ** 2 for t in ca.keys() & cb.keys())
    na = math.sqrt(sum((n * w(t)) ** 2 for t, n in ca.items()))
    nb = math.sqrt(sum((n * w(t)) ** 2 for t, n in cb.items()))
    s = dot / (na * nb)
    da, db = {t for t in ca if t[0].isdigit()}, {t for t in cb if t[0].isdigit()}
    if da and db and not da & db:
        s *= 0.75
    sa, sb = ca.keys() & SUBJECTS, cb.keys() & SUBJECTS
    if sa and sb and not sa & sb:
        s *= 0.5
    for pair in OPPOSITE:
        xa, xb = ca.keys() & pair, cb.keys() & pair
        if xa and xb and not xa & xb:
            s *= 0.5
    if ca.keys() & RESULTS and cb.keys() & RESULTS and not set(a[:2]) & set(b[:2]):
        s *= 0.5  # company results: the company comes first in the headline
    return s


THRESHOLD = 0.5


@dataclass(slots=True)
class Cluster:
    id: int
    headline: str
    first_seen: datetime
    last_seen: datetime
    sources: set[str] = field(default_factory=set)
    titles: list[list[str]] = field(default_factory=list)


class Deduper:
    """Recent clusters held in memory; the worker reloads them from the database at start."""

    def __init__(self, window: timedelta = timedelta(hours=36)):
        self.window = window
        self.clusters: list[Cluster] = []

    def _idf(self) -> dict[str, float]:
        n = len(self.clusters) + 1
        df: Counter[str] = Counter()
        for c in self.clusters:
            df.update({t for ts in c.titles for t in ts})
        return {t: 1.0 + 0.5 * math.log(n / (1 + k)) for t, k in df.items()} if n > 20 else {}

    def match(self, title: str, ts: datetime) -> Cluster | None:
        toks = tokens(title)
        if len(toks) < 3:
            return None
        idf = self._idf()
        best, score = None, THRESHOLD
        for c in self.clusters:
            if abs(ts - c.last_seen) > self.window and abs(ts - c.first_seen) > self.window:
                continue
            s = max((similarity(toks, t, idf) for t in c.titles[-6:]), default=0.0)
            if s > score:
                best, score = c, s
        return best

    def add(self, c: Cluster) -> None:
        self.clusters.append(c)

    def prune(self, now: datetime) -> None:
        self.clusters = [c for c in self.clusters if now - c.last_seen < self.window]
