"""Fetch and parse news feeds. Conditional requests keep the load on publishers near zero between updates."""

from __future__ import annotations

import html
import logging
import re
from calendar import timegm
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import feedparser
import httpx

log = logging.getLogger(__name__)
UA = "IndexDesk/1.0 (personal market dashboard; RSS reader)"
TAG = re.compile(r"<[^>]+>")
SPACE = re.compile(r"\s+")
OFFSET = re.compile(r"(?:[+-]\d{2}:?\d{2}|\bGMT\b|\bUTC\b|\b[ECMP][SD]T\b|(?<=\d)Z)\s*$", re.I)
IST_SUFFIX = re.compile(r"\s*\bIST\b\s*$", re.I)
TRACKING = re.compile(r"^(utm_|fbclid|gclid|ref$|from$|cmpid|mod$)", re.I)


@dataclass(slots=True)
class RawItem:
    source_id: str
    url: str
    title: str
    summary: str
    published_at: datetime


def clean(text: str | None, limit: int = 600) -> str:
    t = SPACE.sub(" ", TAG.sub(" ", html.unescape(html.unescape(text or "")))).strip()
    return t if len(t) <= limit else t[: limit - 1].rsplit(" ", 1)[0] + "…"


def canonical(url: str) -> str:
    """Same article, same URL: drop tracking parameters and fragments."""
    p = urlsplit(url.strip())
    q = [(k, v) for k, v in parse_qsl(p.query) if not TRACKING.match(k)]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/") or "/", urlencode(q), ""))


def _naive(raw: str, tz: ZoneInfo) -> datetime | None:
    """A date string without an offset, read in the given zone."""
    try:
        return parsedate_to_datetime(raw).replace(tzinfo=tz)
    except (TypeError, ValueError):
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%b %d, %Y %H:%M:%S", "%d %b, %Y %H:%M", "%d-%b-%Y %H:%M:%S", "%b %d, %Y %I:%M %p"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    return None


def parse_time(entry: Any, naive_tz: str, now: datetime) -> datetime | None:
    """Many Indian feeds omit the time-zone offset. feedparser then assumes UTC, which would put every story 5½ hours
    in the future, so a string without an offset is read in the feed's own zone."""
    field = "published" if "published" in entry else "updated"
    raw = str(entry.get(field) or "").strip()
    st = entry.get(f"{field}_parsed")
    ts: datetime | None = None
    if IST_SUFFIX.search(raw):
        ts = _naive(IST_SUFFIX.sub("", raw), ZoneInfo("Asia/Kolkata"))
    elif raw and not OFFSET.search(raw):
        ts = _naive(raw, ZoneInfo(naive_tz))
    elif st:
        ts = datetime.fromtimestamp(timegm(st), UTC)
    if ts is None:
        return None
    ts = ts.astimezone(UTC)
    if ts > now + timedelta(minutes=10):
        return None  # still in the future: the date is not usable
    return ts


def parse_feed(source_id: str, body: bytes, naive_tz: str, now: datetime, max_age_h: int = 72) -> list[RawItem]:
    d = feedparser.parse(body)
    if d.bozo and not d.entries:
        raise ValueError(f"not a readable feed ({type(d.get('bozo_exception')).__name__})")
    out: list[RawItem] = []
    for e in d.entries:
        link, title = e.get("link"), clean(e.get("title"), 300)
        if not link or not title or not link.lower().startswith(("http://", "https://")):
            continue
        ts = parse_time(e, naive_tz, now)
        if ts is None or now - ts > timedelta(hours=max_age_h):
            continue
        out.append(RawItem(source_id, canonical(link), title, clean(e.get("summary") or e.get("description")), ts))
    return out


async def fetch(client: httpx.AsyncClient, src: dict[str, Any], now: datetime) -> tuple[list[RawItem], dict[str, str | None]] | None:
    """None when the feed has not changed since last time."""
    headers = {"User-Agent": UA, "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.5"}
    if src.get("etag"):
        headers["If-None-Match"] = src["etag"]
    if src.get("last_modified"):
        headers["If-Modified-Since"] = src["last_modified"]
    r = await client.get(src["url"], headers=headers)
    if r.status_code == 304:
        return None
    r.raise_for_status()
    if len(r.content) > 5_000_000:
        raise ValueError("feed is larger than 5 MB")
    items = parse_feed(src["id"], r.content, src["naive_tz"], now)
    return items, {"etag": r.headers.get("etag"), "last_modified": r.headers.get("last-modified")}
