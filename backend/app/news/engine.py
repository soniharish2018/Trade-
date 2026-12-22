"""Live news: fetch every feed, group reports of the same event, have a model assess new events, and keep a news
score per index. Big, confirmed stories raise an alert."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import asyncpg
import httpx

from ..alerts.push import Alerts
from ..analysis.bars import Bars
from ..brain.hf import HuggingFace
from ..bus import Bus
from ..domain import INDICES, IndexCode, utcnow
from .classify import classify
from .dedupe import Cluster, Deduper, tokens
from .feeds import RawItem, fetch
from .scoring import priced_in, score_news, verification

log = logging.getLogger(__name__)


@dataclass
class NewsEngine:
    pool: asyncpg.Pool
    bus: Bus
    alerts: Alerts
    hf: HuggingFace | None
    model: Any  # callable returning the current news model id
    bars: Any  # callable: index code -> 1-minute Bars of the index
    daily_atr: Any  # callable: index code -> average daily range
    news: dict[IndexCode, Any]
    poll_s: int = 45

    def __post_init__(self) -> None:
        self.dedupe = Deduper()
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=8.0), follow_redirects=True)
        self.feeds_ok = False

    async def load(self) -> None:
        since = utcnow() - timedelta(hours=36)
        rows = await self.pool.fetch(
            """SELECT c.id, c.headline, c.first_seen, c.last_seen, array_agg(DISTINCT i.source_id) AS sources, array_agg(i.title) AS titles
               FROM news_clusters c JOIN news_items i ON i.cluster_id=c.id WHERE c.last_seen > $1 GROUP BY c.id""",
            since,
        )
        for r in rows:
            self.dedupe.add(Cluster(r["id"], r["headline"], r["first_seen"], r["last_seen"], set(r["sources"]), [tokens(t) for t in r["titles"]]))

    async def run(self) -> None:
        await self.load()
        while True:
            try:
                await self.cycle()
            except Exception:
                log.exception("news cycle failed")
            await asyncio.sleep(self.poll_s)

    async def cycle(self) -> None:
        now = utcnow()
        sources = [dict(r) for r in await self.pool.fetch("SELECT * FROM news_sources WHERE enabled")]
        results = await asyncio.gather(*(self._fetch(s, now) for s in sources))
        ok = sum(r is not None for r in results)
        self.feeds_ok = ok >= max(1, len(sources) // 3)
        await self.bus.health("news", self.feeds_ok, f"{ok}/{len(sources)} feeds answered")
        fresh: list[int] = []
        for src, items in zip(sources, results, strict=True):
            for it in items or []:
                cid = await self._store(it, src)
                if cid is not None:
                    fresh.append(cid)
        await self._assess(sorted(set(fresh)))
        await self._score(now)
        self.dedupe.prune(now)

    async def _fetch(self, src: dict[str, Any], now: datetime) -> list[RawItem] | None:
        try:
            res = await fetch(self.http, src, now)
        except (httpx.HTTPError, ValueError) as e:
            await self.pool.execute(
                "UPDATE news_sources SET last_error=$2, last_error_at=now(), consecutive_failures=consecutive_failures+1 WHERE id=$1", src["id"], str(e)[:300]
            )
            return None
        if res is None:
            await self.pool.execute("UPDATE news_sources SET last_ok_at=now(), consecutive_failures=0 WHERE id=$1", src["id"])
            return []
        items, meta = res
        await self.pool.execute(
            """UPDATE news_sources SET last_ok_at=now(), consecutive_failures=0, etag=$2, last_modified=$3,
               last_item_at=GREATEST(last_item_at, $4) WHERE id=$1""",
            src["id"], meta["etag"], meta["last_modified"], max((i.published_at for i in items), default=None),
        )
        return items

    async def _store(self, it: RawItem, src: dict[str, Any]) -> int | None:
        """Returns the cluster id when the item adds something new to a cluster."""
        if await self.pool.fetchval("SELECT 1 FROM news_items WHERE url=$1", it.url):
            return None
        c = self.dedupe.match(it.title, it.published_at)
        if c is None:
            cid = await self.pool.fetchval(
                "INSERT INTO news_clusters (headline, first_seen, last_seen, official) VALUES ($1,$2,$2,$3) RETURNING id",
                it.title, it.published_at, src["official"],
            )
            c = Cluster(cid, it.title, it.published_at, it.published_at, set(), [])
            self.dedupe.add(c)
        new_source = src["id"] not in c.sources
        c.sources.add(src["id"])
        c.titles.append(tokens(it.title))
        c.last_seen = max(c.last_seen, it.published_at)
        c.first_seen = min(c.first_seen, it.published_at)
        await self.pool.execute(
            """INSERT INTO news_items (cluster_id, source_id, url, title, summary, published_at) VALUES ($1,$2,$3,$4,$5,$6)
               ON CONFLICT (url) DO NOTHING""",
            c.id, src["id"], it.url, it.title, it.summary, it.published_at,
        )
        await self.pool.execute(
            """UPDATE news_clusters SET last_seen=$2, first_seen=LEAST(first_seen,$3), source_count=$4, official=official OR $5 WHERE id=$1""",
            c.id, c.last_seen, c.first_seen, len(c.sources), src["official"],
        )
        return c.id if new_source else None

    async def _assess(self, cluster_ids: list[int]) -> None:
        if not cluster_ids:
            return
        rows = await self.pool.fetch(
            """SELECT c.id, c.headline, c.first_seen, (SELECT summary FROM news_items WHERE cluster_id=c.id ORDER BY published_at LIMIT 1) AS summary,
                      (SELECT string_agg(DISTINCT s.name, ', ') FROM news_items i JOIN news_sources s ON s.id=i.source_id WHERE i.cluster_id=c.id) AS sources
               FROM news_clusters c LEFT JOIN news_assessments a ON a.cluster_id=c.id
               WHERE c.id = ANY($1::bigint[]) AND a.cluster_id IS NULL AND c.first_seen > $2""",
            cluster_ids, utcnow() - timedelta(hours=12),
        )
        for i in range(0, len(rows), 8):
            batch = rows[i : i + 8]
            stories = [{"id": r["id"], "title": r["headline"], "summary": (r["summary"] or "")[:500], "source": r["sources"],
                        "published": r["first_seen"].isoformat()} for r in batch]
            out = await classify(self.hf, self.model(), stories)
            for r in batch:
                a = out[r["id"]]
                await self.pool.execute(
                    """INSERT INTO news_assessments (cluster_id, method, relevant, sentiment, impact, impact_by_index, horizon, category, sectors,
                         key_points, rationale) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) ON CONFLICT (cluster_id) DO NOTHING""",
                    r["id"], a.method, a.relevant, a.sentiment, a.impact, a.by_index, a.horizon, a.category, a.sectors, a.key_points, a.rationale,
                )

    async def recent(self, hours: int = 12, index: str | None = None, limit: int = 60) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            """SELECT c.id, c.headline, c.first_seen AS published_at, c.source_count, c.official, a.method, a.relevant, a.sentiment, a.impact,
                      a.impact_by_index, a.horizon, a.category, a.sectors, a.key_points, a.rationale, a.priced_in, a.priced_in_detail,
                      (SELECT url FROM news_items WHERE cluster_id=c.id ORDER BY published_at LIMIT 1) AS url,
                      (SELECT summary FROM news_items WHERE cluster_id=c.id ORDER BY published_at LIMIT 1) AS summary,
                      (SELECT array_agg(DISTINCT s.name) FROM news_items i JOIN news_sources s ON s.id=i.source_id WHERE i.cluster_id=c.id) AS sources,
                      (SELECT max(s.reliability) FROM news_items i JOIN news_sources s ON s.id=i.source_id WHERE i.cluster_id=c.id) AS reliability
               FROM news_clusters c JOIN news_assessments a ON a.cluster_id=c.id
               WHERE c.first_seen > $1 ORDER BY c.first_seen DESC LIMIT 400""",
            utcnow() - timedelta(hours=hours),
        )
        out = []
        for r in rows:
            d = dict(r)
            d["source"] = (d["sources"] or ["?"])[0]
            d["verification"] = verification(d["source_count"], d["official"])
            if index and abs(int((d["impact_by_index"] or {}).get(index, 0))) < 5:
                continue
            out.append(d)
        return out[:limit] if index else out

    async def _score(self, now: datetime) -> None:
        stories = await self.recent(hours=48)
        for s in stories:
            if not s["relevant"] or abs(s["impact"]) < 10 or now - s["published_at"] > timedelta(hours=8):
                continue
            ref = IndexCode(max(s["impact_by_index"], key=lambda k: abs(s["impact_by_index"][k]))) if s["impact_by_index"] else IndexCode.NIFTY
            b: Bars = self.bars(ref)
            state, detail = priced_in(s["published_at"], int(s["impact_by_index"].get(ref.value, s["impact"])), b, self.daily_atr(ref), now)
            if state != s["priced_in"]:
                s["priced_in"] = state
                await self.pool.execute("UPDATE news_assessments SET priced_in=$2, priced_in_detail=$3 WHERE cluster_id=$1", s["id"], state, detail)
            if abs(s["impact"]) >= 50 and s["verification"] != "SINGLE_SOURCE" and now - s["published_at"] < timedelta(minutes=30):
                word = "positive" if s["impact"] > 0 else "negative"
                await self.alerts.send("NEWS", f"Major {word} news: {s['headline'][:90]}", f"{s['source']}. Effect on NIFTY {s['impact_by_index'].get('NIFTY', 0):+d}, "
                                       f"BANK NIFTY {s['impact_by_index'].get('BANKNIFTY', 0):+d}. {s['rationale'][:160]}", data={"news_id": s["id"]},
                                       dedupe=f"news:{s['id']}", within=timedelta(days=2))
        for code in INDICES:
            self.news[code] = score_news(code, [s for s in stories if s["relevant"]], now, self.feeds_ok)
        top = [news_item(s) for s in stories[:40]]
        await self.bus.set_state("news", top)
        await self.bus.publish("news", top[:10])


def news_item(s: dict[str, Any]) -> dict[str, Any]:
    keep = ("id", "headline", "summary", "url", "source", "sources", "source_count", "official", "published_at", "impact", "impact_by_index",
            "sentiment", "horizon", "category", "verification", "priced_in", "method", "key_points", "rationale", "relevant")
    return {k: s.get(k) for k in keep}

