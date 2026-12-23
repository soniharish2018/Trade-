"""Upstox adapter: live feed, candles, option chain, contract master, global markets, FII/DII, holidays, news, and the
daily login.

Works with the day's login token, or with the free read-only Analytics Token (valid one year) so the stream runs
without a daily login.
"""

from __future__ import annotations

import gzip
import logging
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

import orjson
import websockets

from ..clock import ist_day
from ..domain import (
    INDICES,
    IST,
    VIX_KEY,
    VIX_UPSTOX_KEY,
    Candle,
    Contract,
    Flow,
    GlobalQuote,
    IndexCode,
    OptionChain,
    OptionQuote,
    Tick,
    fut_key,
    idx_key,
    opt_key,
    utcnow,
)
from . import upstox_feed_pb2 as pb
from .base import AuthRequired, Http, NotSupported, ProviderError, RateLimiter, Subscription

log = logging.getLogger(__name__)

UNITS = {"1m": ("minutes", 1, 28), "5m": ("minutes", 5, 28), "15m": ("minutes", 15, 28), "1d": ("days", 1, 3000)}
EXPIRED_INTERVAL = {"1m": "1minute", "5m": "5minute", "15m": "15minute", "1d": "day"}

# Names to look for in Upstox's global instrument file. The first pattern that matches wins, so the exact keys do
# not need to be known in advance. Anything that does not resolve is reported as UNAVAILABLE.
GLOBAL_PATTERNS: list[tuple[str, str, str, list[str]]] = [
    ("GIFTNIFTY", "GIFT NIFTY", "India", [r"\bGIFT\s*NIFTY\b", r"\bSGX\s*NIFTY\b"]),
    ("DOW", "Dow Jones", "US", [r"^DOW JONES$", r"\bDOW JONES\b(?!.*FUT)", r"^US 30$"]),
    ("SPX", "S&P 500", "US", [r"^S&P( 500)?$", r"\bS&P 500\b(?!.*FUT)"]),
    ("NASDAQ", "NASDAQ", "US", [r"^NASDAQ( COMPOSITE)?$", r"\bNASDAQ\b(?!.*FUT)", r"^US TECH 100$"]),
    ("NIKKEI", "Nikkei 225", "Asia", [r"\bNIKKEI\b"]),
    ("HANGSENG", "Hang Seng", "Asia", [r"\bHANG SENG\b"]),
    ("SHANGHAI", "Shanghai Composite", "Asia", [r"\bSHANGHAI\b", r"\bSSE\b"]),
    ("DAX", "DAX", "Europe", [r"\bDAX\b"]),
    ("FTSE", "FTSE 100", "Europe", [r"\bFTSE\b"]),
    ("USVIX", "US VIX", "Volatility", [r"^(CBOE )?VIX$", r"\bUS VIX\b", r"\bCBOE VOLATILITY\b"]),
    ("USDINR", "USD/INR", "Currency", [r"\bUSD\s*/?\s*INR\b"]),
    ("BRENT", "Brent crude", "Commodity", [r"\bBRENT\b", r"^BZUSD$"]),
    ("NATGAS", "Natural gas", "Commodity", [r"\bNATURAL GAS\b", r"^NGUSD$"]),
    ("GOLD", "Gold", "Commodity", [r"\bGOLD\b", r"^GCUSD$"]),
    ("SILVER", "Silver", "Commodity", [r"\bSILVER\b", r"^SIUSD$"]),
    ("US10Y", "US 10-year yield", "Bonds", [r"\bUS\s*10\s*-?\s*Y", r"\b10[- ]YEAR\b"]),
]


def norm_iv(iv: float | None) -> float | None:
    """Percent. The REST chain sends percent, the socket sends a fraction; index IV is never below 3%."""
    if not iv or iv <= 0:
        return None
    return iv * 100 if iv < 3 else iv


def _ms(v: Any) -> datetime | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(n / 1000, UTC) if n > 0 else None


def _pos(v: float | None) -> float | None:
    return float(v) if v else None


TokenSource = str | Callable[[], Awaitable[str | None]]


class UpstoxAuth:
    """The daily login: Upstox's login page sends the browser back to our callback with a code, which is exchanged for
    the day's access token. The redirect URL must match one registered in the Upstox app exactly."""

    def __init__(self, api_key: str, api_secret: str, *, base_url: str, login_url: str, redirect_url: str):
        self.api_key, self.api_secret, self.login_base, self.redirect_url = api_key, api_secret, login_url, redirect_url
        self.http = Http(base_url)

    async def close(self) -> None:
        await self.http.close()

    def login_url(self, state: str) -> str:
        q = {"response_type": "code", "client_id": self.api_key, "redirect_uri": self.redirect_url, "state": state}
        return f"{self.login_base}?{urlencode(q)}"

    async def exchange(self, code: str) -> tuple[str, str | None]:
        """Access token and the account holder's name. The answer is not wrapped in status/data."""
        r = await self.http.request(
            "POST",
            "/v2/login/authorization/token",
            data={"code": code, "client_id": self.api_key, "client_secret": self.api_secret, "redirect_uri": self.redirect_url,
                  "grant_type": "authorization_code"},
            headers={"Accept": "application/json"},
        )
        try:
            d = orjson.loads(r.content)
        except orjson.JSONDecodeError as e:
            raise ProviderError("Upstox sent an unreadable token response") from e
        token = d.get("access_token") or (d.get("data") or {}).get("access_token")
        if not token:
            errs = d.get("errors") or [{}]
            raise ProviderError(str(errs[0].get("message") or "Upstox did not return an access token"))
        return str(token), d.get("user_name") or d.get("user_id")


class UpstoxProvider:
    name = "upstox"

    def __init__(self, token: TokenSource, *, base_url: str, ws_url: str, assets_url: str):
        self._token = token
        self.ws_url = ws_url
        self.assets_url = assets_url
        # Published limits: 50/s, 500/min, 2000 per 30 min. We stay under all three.
        self.http = Http(base_url, limiter=RateLimiter((25, 1.0), (400, 60.0), (1800, 1800.0)))
        self.assets = Http(assets_url, timeout=60.0)
        self._global_map: dict[str, dict[str, Any]] | None = None
        self._global_map_day: date | None = None
        self._news_keys: dict[str, str] = {}

    async def close(self) -> None:
        await self.http.close()
        await self.assets.close()

    async def _headers(self) -> dict[str, str]:
        token = self._token if isinstance(self._token, str) else await self._token()
        if not token:
            raise AuthRequired("Upstox login needed for today")
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    async def _get(self, path: str, params: Any = None) -> Any:
        d = await self.http.get_json(path, params=params, headers=await self._headers())
        if not isinstance(d, dict) or d.get("status") != "success":
            raise ProviderError(f"upstox {path}: unexpected response")
        return d.get("data")

    # ---------- contract master ----------

    async def _asset(self, name: str) -> list[dict[str, Any]]:
        r = await self.assets.request("GET", f"/{name}.json.gz")
        raw = gzip.decompress(r.content) if r.content[:2] == b"\x1f\x8b" else r.content
        return orjson.loads(raw)

    async def contracts(self) -> list[Contract]:
        by_key = {s.upstox_key: s.code for s in INDICES.values()}
        out: list[Contract] = []
        for exchange in ("NSE", "BSE"):
            for d in await self._asset(exchange):
                code = by_key.get(d.get("underlying_key") or "")
                kind = d.get("instrument_type")
                if code is None or kind not in ("FUT", "CE", "PE"):
                    continue
                exp = _ms(d.get("expiry"))
                if exp is None:
                    continue
                tick = float(d.get("tick_size") or 5.0)
                out.append(
                    Contract(
                        index=code,
                        kind=kind,
                        expiry=ist_day(exp),
                        strike=float(d["strike_price"]) if kind != "FUT" else None,
                        lot_size=int(d["lot_size"]),
                        tick_size=tick / 100 if tick >= 1 else tick,  # the file quotes paise
                        provider=self.name,
                        provider_key=d["instrument_key"],
                        symbol=d.get("trading_symbol") or d["instrument_key"],
                    )
                )
        if not out:
            raise ProviderError("upstox instrument file had no index contracts")
        return out

    # ---------- live feed ----------

    async def _feed_url(self) -> tuple[str, dict[str, str]]:
        try:
            d = await self._get("/v3/feed/market-data-feed/authorize")
            uri = (d or {}).get("authorizedRedirectUri") or (d or {}).get("authorized_redirect_uri")
            if uri:
                return uri, {}
        except AuthRequired:
            raise
        except ProviderError as e:
            log.warning("feed authorize failed (%s), connecting directly", e)
        return self.ws_url, {"Authorization": (await self._headers())["Authorization"]}

    async def stream(self, sub: Subscription) -> AsyncIterator[list[Tick]]:
        keymap: dict[str, str] = {INDICES[i].upstox_key: idx_key(i) for i in sub.indices}
        if sub.vix:
            keymap[VIX_UPSTOX_KEY] = VIX_KEY
        for c in sub.futures:
            keymap[c.provider_key] = fut_key(c.index)
        full = list(keymap)
        opts: dict[str, str] = {
            c.provider_key: opt_key(c.index, c.expiry, c.strike or 0.0, c.kind) for c in sub.options
        }
        keymap.update(opts)

        url, headers = await self._feed_url()
        async with websockets.connect(
            url, additional_headers=headers or None, max_size=2**24, open_timeout=15, ping_interval=20, ping_timeout=20
        ) as ws:
            for mode, keys in (("full", full), ("option_greeks", list(opts))):
                for i in range(0, len(keys), 500):
                    msg = {
                        "guid": uuid.uuid4().hex,
                        "method": "sub",
                        "data": {"mode": mode, "instrumentKeys": keys[i : i + 500]},
                    }
                    await ws.send(orjson.dumps(msg))  # the server expects a binary frame
            async for raw in ws:
                if isinstance(raw, str):
                    continue
                ticks = self.decode(raw, keymap)
                if ticks:
                    yield ticks

    @staticmethod
    def decode(raw: bytes, keymap: dict[str, str]) -> list[Tick]:
        msg = pb.FeedResponse()
        msg.ParseFromString(raw)
        now = utcnow()
        server_ts = _ms(msg.currentTs) or now
        out: list[Tick] = []
        for pkey, feed in msg.feeds.items():
            key = keymap.get(pkey)
            if key is None:
                continue
            which = feed.WhichOneof("FeedUnion")
            t: Tick | None = None
            if which == "fullFeed":
                sub = feed.fullFeed.WhichOneof("FullFeedUnion")
                if sub == "indexFF":
                    f = feed.fullFeed.indexFF
                    t = Tick(key, _ms(f.ltpc.ltt) or server_ts, f.ltpc.ltp, "upstox", prev_close=_pos(f.ltpc.cp))
                    _day_ohlc(t, f.marketOHLC)
                elif sub == "marketFF":
                    m = feed.fullFeed.marketFF
                    t = Tick(
                        key,
                        _ms(m.ltpc.ltt) or server_ts,
                        m.ltpc.ltp,
                        "upstox",
                        prev_close=_pos(m.ltpc.cp),
                        volume=int(m.vtt),
                        oi=_pos(m.oi),
                        atp=_pos(m.atp),
                    )
                    _day_ohlc(t, m.marketOHLC)
                    if m.marketLevel.bidAskQuote:
                        _best(t, m.marketLevel.bidAskQuote[0])
            elif which == "firstLevelWithGreeks":
                g = feed.firstLevelWithGreeks
                t = Tick(
                    key,
                    _ms(g.ltpc.ltt) or server_ts,
                    g.ltpc.ltp,
                    "upstox",
                    prev_close=_pos(g.ltpc.cp),
                    volume=int(g.vtt),
                    oi=_pos(g.oi),
                    iv=norm_iv(g.iv),
                    delta=g.optionGreeks.delta or None,
                    gamma=g.optionGreeks.gamma or None,
                    theta=g.optionGreeks.theta or None,
                    vega=g.optionGreeks.vega or None,
                )
                _best(t, g.firstDepth)
            elif which == "ltpc":
                t = Tick(key, _ms(feed.ltpc.ltt) or server_ts, feed.ltpc.ltp, "upstox", prev_close=_pos(feed.ltpc.cp))
            if t is not None and t.ltp > 0:
                t.recv_ts = now
                out.append(t)
        return out

    # ---------- candles ----------

    def _provider_key(self, key: str, contract: Contract | None) -> str:
        if contract is not None:
            if contract.provider != self.name:
                raise NotSupported(f"{contract.symbol} is a {contract.provider} contract")
            return contract.provider_key
        if key == VIX_KEY:
            return VIX_UPSTOX_KEY
        if key.startswith("IDX:"):
            return INDICES[IndexCode(key[4:])].upstox_key
        raise ProviderError(f"upstox needs a contract for {key}")

    async def candles(
        self, key: str, tf: str, start: datetime, end: datetime, contract: Contract | None = None
    ) -> list[Candle]:
        unit, step, max_days = UNITS[tf]
        pkey = quote(self._provider_key(key, contract), safe="")
        d0, d1 = ist_day(start), ist_day(end)
        today = ist_day(utcnow())
        bars: dict[datetime, Candle] = {}
        cur = d0
        while cur <= min(d1, today):
            to = min(cur + timedelta(days=max_days - 1), d1, today)
            data = await self._get(f"/v3/historical-candle/{pkey}/{unit}/{step}/{to}/{cur}")
            _collect(bars, data)
            cur = to + timedelta(days=1)
        if d1 >= today and tf != "1d":  # history excludes the running day
            _collect(bars, await self._get(f"/v3/historical-candle/intraday/{pkey}/{unit}/{step}"))
        return [bars[t] for t in sorted(bars) if start <= t < end]

    # ---------- option chain ----------

    async def chain(self, index: IndexCode, expiry: date, contracts: Iterable[Contract]) -> OptionChain:
        by_key = {c.provider_key: c for c in contracts}
        data = await self._get(
            "/v2/option/chain", {"instrument_key": INDICES[index].upstox_key, "expiry_date": expiry.isoformat()}
        )
        if not data:
            raise ProviderError(f"upstox sent an empty option chain for {index} {expiry}")
        now = utcnow()
        quotes: list[OptionQuote] = []
        spot = 0.0
        lot = 0
        for row in data:
            spot = float(row.get("underlying_spot_price") or spot)
            for side, k in (("CE", "call_options"), ("PE", "put_options")):
                leg = row.get(k) or {}
                m, g = leg.get("market_data") or {}, leg.get("option_greeks") or {}
                pkey = leg.get("instrument_key")
                c = by_key.get(pkey or "")
                lot = c.lot_size if c else lot
                quotes.append(
                    OptionQuote(
                        strike=float(row["strike_price"]),
                        side=side,
                        ltp=_pos(m.get("ltp")),
                        bid=_pos(m.get("bid_price")),
                        ask=_pos(m.get("ask_price")),
                        bid_qty=m.get("bid_qty"),
                        ask_qty=m.get("ask_qty"),
                        volume=m.get("volume"),
                        oi=m.get("oi"),
                        prev_oi=m.get("prev_oi"),
                        close=_pos(m.get("close_price")),
                        iv=norm_iv(g.get("iv")),
                        delta=g.get("delta"),
                        gamma=g.get("gamma"),
                        theta=g.get("theta"),
                        vega=g.get("vega"),
                        provider_key=pkey,
                        symbol=c.symbol if c else None,
                        ts=now,
                    )
                )
        return OptionChain(index, expiry, spot, now, self.name, lot, quotes)

    # ---------- expired options (Upstox Plus plan) ----------

    async def expired_expiries(self, index: IndexCode, year: int) -> list[date]:
        data = await self._get("/v2/expired-instruments/expiries", {"instrument_key": INDICES[index].upstox_key})
        return sorted(d for d in (date.fromisoformat(str(x)[:10]) for x in data or []) if d.year == year)

    async def expired_contracts(self, index: IndexCode, expiry: date) -> list[Contract]:
        data = await self._get(
            "/v2/expired-instruments/option/contract",
            {"instrument_key": INDICES[index].upstox_key, "expiry_date": expiry.isoformat()},
        )
        return [
            Contract(
                index,
                d["instrument_type"],
                expiry,
                float(d["strike_price"]),
                int(d["lot_size"]),
                0.05,
                self.name,
                d["instrument_key"],
                d.get("trading_symbol") or d["instrument_key"],
            )
            for d in data or []
            if d.get("instrument_type") in ("CE", "PE")
        ]

    async def expired_candles(self, contract: Contract, tf: str, start: datetime, end: datetime) -> list[Candle]:
        k = quote(contract.provider_key, safe="")
        data = await self._get(
            f"/v2/expired-instruments/historical-candle/{k}/{EXPIRED_INTERVAL[tf]}/{ist_day(end)}/{ist_day(start)}"
        )
        bars: dict[datetime, Candle] = {}
        _collect(bars, data)
        return [bars[t] for t in sorted(bars) if start <= t < end]

    # ---------- global markets ----------

    async def _globals(self) -> dict[str, dict[str, Any]]:
        today = ist_day(utcnow())
        if self._global_map is None or self._global_map_day != today:
            rows = await self._asset("global")
            self._global_map = resolve_globals(rows)
            self._global_map_day = today
            missing = [c for c, *_ in GLOBAL_PATTERNS if c not in self._global_map]
            if missing:
                log.info("not in Upstox's global file, shown as unavailable: %s", ", ".join(missing))
        return self._global_map

    async def global_quotes(self) -> list[GlobalQuote]:
        gmap = await self._globals()
        if not gmap:
            raise ProviderError("no global instruments resolved")
        keys = ",".join(d["instrument_key"] for d in gmap.values())
        data = await self._get("/v2/market-quote/quotes", {"instrument_key": keys})
        by_token = {str(v.get("instrument_token")): v for v in (data or {}).values()}
        meta = {c: (n, g) for c, n, g, _ in GLOBAL_PATTERNS}
        out: list[GlobalQuote] = []
        for code, d in gmap.items():
            q = by_token.get(d["instrument_key"])
            if not q or not q.get("last_price"):
                continue
            last = float(q["last_price"])
            nc = q.get("net_change")
            prev = last - float(nc) if nc is not None else (q.get("ohlc") or {}).get("close")
            name, group = meta[code]
            ts = _ms(q.get("last_trade_time")) or _iso(q.get("timestamp")) or utcnow()
            out.append(GlobalQuote(code, name, group, last, prev, ts, self.name, _latency(d.get("latency"))))
        return out

    async def global_daily(self, days: int = 120) -> dict[str, list[tuple[date, float]]]:
        """Daily closes, for correlations."""
        end = ist_day(utcnow())
        start = end - timedelta(days=days * 7 // 5 + 10)
        out: dict[str, list[tuple[date, float]]] = {}
        for code, d in (await self._globals()).items():
            try:
                data = await self._get(
                    f"/v3/historical-candle/{quote(d['instrument_key'], safe='')}/days/1/{end}/{start}"
                )
            except ProviderError as e:
                log.info("no daily history for %s: %s", code, e)
                continue
            bars: dict[datetime, Candle] = {}
            _collect(bars, data)
            out[code] = [(ist_day(t), bars[t].close) for t in sorted(bars)]
        return out

    # ---------- institutional flows ----------

    async def flows(self, since: date) -> list[Flow]:
        out: list[Flow] = []
        fii = await self._get(
            "/v2/market/fii",
            [
                ("data_type", "NSE_EQ|CASH"),
                ("data_type", "NSE_FO|INDEX_FUTURES"),
                ("data_type", "NSE_FO|INDEX_OPTIONS"),
                ("interval", "1D"),
                ("from", since.isoformat()),
            ],
        )
        dii = await self._get(
            "/v2/market/dii", [("data_type", "NSE_EQ|CASH"), ("interval", "1D"), ("from", since.isoformat())]
        )
        for who, data in (("FII", fii), ("DII", dii)):
            for dtype, rows in (data or {}).items():
                seg = dtype.split("|")[-1]
                for r in rows or []:
                    ts = _ms(r.get("time_stamp"))
                    if ts is None:
                        continue
                    out.append(
                        Flow(
                            ist_day(ts),
                            who,
                            seg,
                            _crore(r.get("buy_amount")),
                            _crore(r.get("sell_amount")),
                            _pos(r.get("total_long_contracts")),
                            _pos(r.get("total_short_contracts")),
                            self.name,
                        )
                    )
        return out

    # ---------- calendar ----------

    async def holidays(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for d in await self._get("/v2/market/holidays") or []:
            day = date.fromisoformat(str(d["date"])[:10])
            closed = set(d.get("closed_exchanges") or [])
            special = next((o for o in d.get("open_exchanges") or [] if o.get("exchange") in ("NSE", "NFO")), None)
            if d.get("holiday_type") == "TRADING_HOLIDAY" and ("NSE" in closed or not special):
                out.append({"day": day, "description": d.get("description") or "Holiday", "open": None, "close": None})
            elif d.get("holiday_type") == "SPECIAL_TIMING" and special:
                o, c = _ms(special.get("start_time")), _ms(special.get("end_time"))
                if o and c:
                    out.append(
                        {
                            "day": day,
                            "description": d.get("description") or "Special session",
                            "open": o.astimezone(IST).time().replace(tzinfo=None),
                            "close": c.astimezone(IST).time().replace(tzinfo=None),
                        }
                    )
        return out

    # ---------- company news for index heavyweights ----------

    async def company_news(self, symbols: list[str]) -> list[dict[str, Any]]:
        for s in symbols:
            if s not in self._news_keys:
                rows = await self._get(
                    "/v2/instruments/search", {"query": s, "exchanges": "NSE", "segments": "EQ", "records": 10}
                )
                hit = next((r for r in rows or [] if r.get("trading_symbol") == s and "EQ" in str(r.get("segment"))), None)
                if hit:
                    self._news_keys[s] = hit["instrument_key"]
        keys = [self._news_keys[s] for s in symbols if s in self._news_keys]
        if not keys:
            return []
        data = await self._get(
            "/v2/news", {"category": "instrument_keys", "instrument_keys": ",".join(keys), "page_size": 50}
        )
        return list(_articles(data))


def resolve_globals(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    used: set[str] = set()
    for code, _name, _group, patterns in GLOBAL_PATTERNS:
        for pat in patterns:
            rx = re.compile(pat, re.I)
            hit = next(
                (
                    r
                    for r in rows
                    if r.get("instrument_key") not in used
                    and any(rx.search(str(r.get(f) or "")) for f in ("name", "trading_symbol", "short_name"))
                ),
                None,
            )
            if hit:
                out[code] = hit
                used.add(hit["instrument_key"])
                break
    return out


def _articles(node: Any) -> Iterable[dict[str, Any]]:
    if isinstance(node, dict):
        if node.get("heading") and node.get("article_link"):
            yield node
        else:
            for v in node.values():
                yield from _articles(v)
    elif isinstance(node, list):
        for v in node:
            yield from _articles(v)


def _day_ohlc(t: Tick, block: Any) -> None:
    for o in block.ohlc:
        if o.interval == "1d":
            t.open, t.high, t.low = _pos(o.open), _pos(o.high), _pos(o.low)


def _best(t: Tick, q: Any) -> None:
    t.bid, t.ask = _pos(q.bidP), _pos(q.askP)
    t.bid_qty, t.ask_qty = int(q.bidQ) or None, int(q.askQ) or None


def _collect(into: dict[datetime, Candle], data: Any) -> None:
    for c in (data or {}).get("candles") or []:
        ts = datetime.fromisoformat(c[0]).astimezone(UTC)
        into[ts] = Candle(
            ts, float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5] or 0), _pos(c[6]) if len(c) > 6 else None
        )


def _iso(v: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(v)).astimezone(UTC) if v else None
    except ValueError:
        return None


def _latency(v: Any) -> int:
    """'120 Seconds' -> 120"""
    m = re.search(r"(\d+)\s*(sec|min)?", str(v or ""), re.I)
    if not m:
        return 0
    n = int(m.group(1))
    return n * 60 if (m.group(2) or "").lower() == "min" else n


def _crore(v: Any) -> float:
    """FII rows come in crore, DII rows have been documented in rupees. One crore is 1e7 rupees and daily flows
    are never above 1e7 crore, so the unit is unambiguous from the size."""
    x = float(v or 0)
    return x / 1e7 if abs(x) >= 1e7 else x
