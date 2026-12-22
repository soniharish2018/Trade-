"""Zerodha Kite Connect adapter: live binary feed, candles, option chain from quotes, contract master.

Kite issues a new access token per login and it expires early the next morning, so someone has to log in once
every trading day (Settings > Connect Zerodha in the app, or the admin panel). The adapter reads the current token
through `token()` on each use and raises AuthRequired when there is none.
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import struct
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from urllib.parse import urlencode

import orjson
import websockets

from ..clock import ist_day
from ..domain import (
    INDICES,
    IST,
    VIX_KEY,
    VIX_KITE_SYMBOL,
    Candle,
    Contract,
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
from .base import AuthRequired, Http, NotSupported, ProviderError, RateLimiter, Subscription

log = logging.getLogger(__name__)

INTERVAL = {"1m": ("minute", 60), "5m": ("5minute", 100), "15m": ("15minute", 200), "1d": ("day", 2000)}
SEG_CDS, SEG_BCD, SEG_NCO = 3, 6, 12

# (code, display name, group, exchange, name column)
COMMODITIES = [
    ("CRUDE", "Crude oil (MCX)", "Commodity", "MCX", "CRUDEOIL"),
    ("NATGAS", "Natural gas (MCX)", "Commodity", "MCX", "NATURALGAS"),
    ("GOLD", "Gold (MCX)", "Commodity", "MCX", "GOLD"),
    ("SILVER", "Silver (MCX)", "Commodity", "MCX", "SILVER"),
    ("USDINR", "USD/INR future", "Currency", "CDS", "USDINR"),
]


def next_expiry_of_token(now: datetime) -> datetime:
    """Kite tokens are flushed around 06:00 IST; treat 05:55 as the end so we never use a dead one."""
    local = now.astimezone(IST)
    cut = datetime.combine(local.date(), time(5, 55), IST)
    return (cut if local < cut else cut + timedelta(days=1)).astimezone(UTC)


class KiteProvider:
    name = "kite"

    def __init__(
        self,
        api_key: str,
        api_secret: str | None,
        token: Callable[[], Awaitable[str | None]],
        *,
        base_url: str,
        ws_url: str,
        login_url: str,
    ):
        self.api_key, self.api_secret, self._token = api_key, api_secret, token
        self.ws_url, self.login_base = ws_url, login_url
        self.http = Http(base_url, limiter=RateLimiter((8, 1.0)))
        self.quote_limit = RateLimiter((1, 1.05))
        self.history_limit = RateLimiter((3, 1.05))
        self._index_tokens: dict[str, int] = {}
        self._commodity: dict[str, dict[str, str]] | None = None
        self._commodity_day: date | None = None
        # Kite pushes order updates on the same socket as prices; the trading desk listens here.
        self.on_order: Callable[[dict[str, Any]], None] | None = None

    async def close(self) -> None:
        await self.http.close()

    # ---------- login ----------

    def login_url(self, state: str) -> str:
        q = {"v": "3", "api_key": self.api_key, "redirect_params": urlencode({"state": state})}
        return f"{self.login_base}?{urlencode(q)}"

    async def exchange(self, request_token: str) -> str:
        if not self.api_secret:
            raise AuthRequired("KITE_API_SECRET is not set")
        checksum = hashlib.sha256(f"{self.api_key}{request_token}{self.api_secret}".encode()).hexdigest()
        r = await self.http.request(
            "POST",
            "/session/token",
            data={"api_key": self.api_key, "request_token": request_token, "checksum": checksum},
            headers={"X-Kite-Version": "3"},
        )
        token = (orjson.loads(r.content).get("data") or {}).get("access_token")
        if not token:
            raise ProviderError("Kite did not return an access token")
        return str(token)

    async def _headers(self) -> dict[str, str]:
        t = await self._token()
        if not t:
            raise AuthRequired("Zerodha login needed for today")
        return {"X-Kite-Version": "3", "Authorization": f"token {self.api_key}:{t}"}

    async def _get(self, path: str, params: Any = None, limiter: RateLimiter | None = None) -> Any:
        d = await self.http.get_json(path, params=params, headers=await self._headers(), limiter=limiter)
        if d.get("status") != "success":
            raise ProviderError(f"kite {path}: {d.get('message')}")
        return d["data"]

    async def _csv(self, exchange: str) -> list[dict[str, str]]:
        r = await self.http.request("GET", f"/instruments/{exchange}", headers=await self._headers())
        return list(csv.DictReader(io.StringIO(r.text)))

    # ---------- contract master ----------

    async def contracts(self) -> list[Contract]:
        out: list[Contract] = []
        for exchange in ("NFO", "BFO"):
            names = {s.kite_name: s.code for s in INDICES.values() if s.kite_fno_exchange == exchange}
            for r in await self._csv(exchange):
                code = names.get(r["name"])
                if code is None or r["instrument_type"] not in ("FUT", "CE", "PE") or not r["expiry"]:
                    continue
                out.append(
                    Contract(
                        code,
                        r["instrument_type"],
                        date.fromisoformat(r["expiry"]),
                        float(r["strike"]) if r["instrument_type"] != "FUT" else None,
                        int(r["lot_size"]),
                        float(r["tick_size"]),
                        self.name,
                        r["instrument_token"],
                        f"{exchange}:{r['tradingsymbol']}",
                    )
                )
        if not out:
            raise ProviderError("kite instrument file had no index contracts")
        return out

    async def index_token(self, symbol: str) -> int:
        if symbol not in self._index_tokens:
            exchange, ts = symbol.split(":", 1)
            for r in await self._csv(exchange):
                if "INDICES" in (r.get("segment") or ""):
                    self._index_tokens[f"{exchange}:{r['tradingsymbol']}"] = int(r["instrument_token"])
            if symbol not in self._index_tokens:
                raise ProviderError(f"kite has no index {ts}")
        return self._index_tokens[symbol]

    # ---------- live feed ----------

    async def stream(self, sub: Subscription) -> AsyncIterator[list[Tick]]:
        keymap: dict[int, str] = {await self.index_token(INDICES[i].kite_symbol): idx_key(i) for i in sub.indices}
        if sub.vix:
            keymap[await self.index_token(VIX_KITE_SYMBOL)] = VIX_KEY
        for c in sub.futures:
            keymap[int(c.provider_key)] = fut_key(c.index)
        for c in sub.options:
            keymap[int(c.provider_key)] = opt_key(c.index, c.expiry, c.strike or 0.0, c.kind)
        token = await self._token()
        if not token:
            raise AuthRequired("Zerodha login needed for today")
        url = f"{self.ws_url}?{urlencode({'api_key': self.api_key, 'access_token': token})}"
        try:
            async with websockets.connect(url, max_size=2**24, open_timeout=15, ping_interval=20, ping_timeout=20) as ws:
                tokens = list(keymap)
                for i in range(0, len(tokens), 500):
                    part = tokens[i : i + 500]
                    await ws.send(orjson.dumps({"a": "subscribe", "v": part}).decode())
                    await ws.send(orjson.dumps({"a": "mode", "v": ["full", part]}).decode())
                async for raw in ws:
                    if isinstance(raw, str):
                        m = orjson.loads(raw)
                        if m.get("type") == "order" and self.on_order and isinstance(m.get("data"), dict):
                            self.on_order(m["data"])
                        elif m.get("type") == "error":
                            raise ProviderError(f"kite feed: {m.get('data')}")
                        continue
                    ticks = self.decode(raw, keymap)
                    if ticks:
                        yield ticks
        except websockets.exceptions.InvalidStatus as e:
            if e.response.status_code in (401, 403):
                raise AuthRequired("Zerodha session expired, log in again") from e
            raise ProviderError(f"kite feed refused: {e.response.status_code}") from e

    @staticmethod
    def decode(raw: bytes, keymap: dict[int, str]) -> list[Tick]:
        """Kite's packed big-endian frames. Lengths: 8 LTP, 28/32 index, 44 quote, 184 full with depth."""
        if len(raw) < 4:
            return []  # heartbeat
        now = utcnow()
        out: list[Tick] = []
        (count,) = struct.unpack_from(">H", raw, 0)
        pos = 2
        for _ in range(count):
            if pos + 2 > len(raw):
                break
            (length,) = struct.unpack_from(">H", raw, pos)
            pos += 2
            p = raw[pos : pos + length]
            pos += length
            if len(p) < 8:
                continue
            token, last = struct.unpack_from(">II", p, 0)
            key = keymap.get(token)
            if key is None:
                continue
            seg = token & 0xFF
            div = 10_000_000.0 if seg == SEG_CDS else 10_000.0 if seg in (SEG_BCD, SEG_NCO) else 100.0
            t = Tick(key, now, last / div, "kite", recv_ts=now)
            if length in (28, 32):
                hi, lo, op, cl = struct.unpack_from(">IIII", p, 8)
                t.high, t.low, t.open, t.prev_close = hi / div or None, lo / div or None, op / div or None, cl / div or None
                if length == 32:
                    t.ts = _epoch(struct.unpack_from(">I", p, 28)[0]) or now
            elif length in (44, 184):
                _ltq, atp, vol, _bq, _sq, op, hi, lo, cl = struct.unpack_from(">9I", p, 8)
                t.atp, t.volume = atp / div or None, vol
                t.open, t.high, t.low, t.prev_close = op / div or None, hi / div or None, lo / div or None, cl / div or None
                if length == 184:
                    _ltt, oi, _oh, _ol, ts = struct.unpack_from(">5I", p, 44)
                    t.oi = float(oi) or None
                    t.ts = _epoch(ts) or now
                    bq, bp = struct.unpack_from(">II", p, 64)
                    aq, ap = struct.unpack_from(">II", p, 64 + 12 * 5)
                    t.bid, t.bid_qty = bp / div or None, bq or None
                    t.ask, t.ask_qty = ap / div or None, aq or None
            if t.ltp > 0:
                out.append(t)
        return out

    # ---------- candles ----------

    async def candles(
        self, key: str, tf: str, start: datetime, end: datetime, contract: Contract | None = None
    ) -> list[Candle]:
        if contract is not None:
            if contract.provider != self.name:
                raise NotSupported(f"{contract.symbol} is a {contract.provider} contract")
            token = int(contract.provider_key)
        elif key == VIX_KEY:
            token = await self.index_token(VIX_KITE_SYMBOL)
        elif key.startswith("IDX:"):
            token = await self.index_token(INDICES[IndexCode(key[4:])].kite_symbol)
        else:
            raise ProviderError(f"kite needs a contract for {key}")
        interval, max_days = INTERVAL[tf]
        bars: dict[datetime, Candle] = {}
        cur = start.astimezone(IST)
        stop = end.astimezone(IST)
        while cur < stop:
            to = min(cur + timedelta(days=max_days - 1), stop)
            data = await self._get(
                f"/instruments/historical/{token}/{interval}",
                {"from": f"{cur:%Y-%m-%d %H:%M:%S}", "to": f"{to:%Y-%m-%d %H:%M:%S}", "oi": 1},
                self.history_limit,
            )
            for c in data["candles"]:
                ts = datetime.fromisoformat(c[0]).astimezone(UTC)
                bars[ts] = Candle(ts, c[1], c[2], c[3], c[4], float(c[5] or 0), (c[6] or None) if len(c) > 6 else None)
            cur = to + timedelta(seconds=1)
        return [bars[t] for t in sorted(bars) if start <= t < end]

    # ---------- option chain ----------

    async def _quote(self, symbols: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for i in range(0, len(symbols), 450):
            out.update(await self._get("/quote", [("i", s) for s in symbols[i : i + 450]], self.quote_limit))
        return out

    async def chain(self, index: IndexCode, expiry: date, contracts: Iterable[Contract]) -> OptionChain:
        """Kite has no option-chain endpoint, so the chain is assembled from quotes. Kite does not send the previous
        day's open interest or Greeks; the ingest layer fills the first from our own history and computes the second."""
        spec = INDICES[index]
        spot = float((await self._quote([spec.kite_symbol]))[spec.kite_symbol]["last_price"])
        legs = [c for c in contracts if c.expiry == expiry and c.strike and abs(c.strike / spot - 1) < 0.06]
        if not legs:
            raise ProviderError(f"no Kite contracts for {index} {expiry}")
        data = await self._quote([c.symbol for c in legs])
        now = utcnow()
        quotes: list[OptionQuote] = []
        for c in legs:
            q = data.get(c.symbol)
            if not q:
                continue
            buy, sell = (q.get("depth") or {}).get("buy") or [], (q.get("depth") or {}).get("sell") or []
            b, a = (buy[0] if buy else {}), (sell[0] if sell else {})
            quotes.append(
                OptionQuote(
                    strike=c.strike or 0.0,
                    side=c.kind,
                    ltp=q.get("last_price") or None,
                    bid=b.get("price") or None,
                    ask=a.get("price") or None,
                    bid_qty=b.get("quantity"),
                    ask_qty=a.get("quantity"),
                    volume=q.get("volume"),
                    oi=q.get("oi"),
                    close=(q.get("ohlc") or {}).get("close") or None,
                    provider_key=c.provider_key,
                    symbol=c.symbol,
                    ts=now,
                )
            )
        return OptionChain(index, expiry, spot, now, self.name, legs[0].lot_size, quotes)

    async def closing_oi(self, contracts: Iterable[Contract], day: date) -> dict[tuple[float, str], tuple[float, float]]:
        """(strike, side) -> (open interest, close) on `day`, from the daily candle. One request per contract."""
        out: dict[tuple[float, str], tuple[float, float]] = {}
        for c in contracts:
            data = await self._get(
                f"/instruments/historical/{c.provider_key}/day",
                {"from": f"{day} 00:00:00", "to": f"{day} 23:59:59", "oi": 1},
                self.history_limit,
            )
            rows = data["candles"]
            if rows and len(rows[-1]) > 6 and c.strike:
                out[(c.strike, c.kind)] = (float(rows[-1][6] or 0), float(rows[-1][4]))
        return out

    # ---------- commodities, currency, GIFT NIFTY ----------

    async def global_quotes(self) -> list[GlobalQuote]:
        today = ist_day(utcnow())
        if self._commodity is None or self._commodity_day != today:
            found: dict[str, dict[str, str]] = {}
            for exchange in ("MCX", "CDS"):
                rows = await self._csv(exchange)
                for code, name, group, ex, col in COMMODITIES:
                    if ex != exchange:
                        continue
                    futs = [
                        r
                        for r in rows
                        if r["name"] == col and r["instrument_type"] == "FUT" and r["expiry"] >= today.isoformat()
                    ]
                    if futs:
                        best = min(futs, key=lambda r: r["expiry"])
                        found[code] = {"i": f"{exchange}:{best['tradingsymbol']}", "name": name, "group": group}
            try:
                gift = next((r for r in await self._csv("NSEIX") if "GIFT" in r["tradingsymbol"].upper()), None)
                if gift:
                    found["GIFTNIFTY"] = {"i": f"NSEIX:{gift['tradingsymbol']}", "name": "GIFT NIFTY", "group": "India"}
            except ProviderError as e:
                log.info("GIFT NIFTY not available from Kite: %s", e)
            self._commodity, self._commodity_day = found, today
        data = await self._quote([m["i"] for m in self._commodity.values()])
        out: list[GlobalQuote] = []
        for code, m in self._commodity.items():
            q = data.get(m["i"])
            if q and q.get("last_price"):
                ts = _local(q.get("timestamp")) or utcnow()
                out.append(
                    GlobalQuote(code, m["name"], m["group"], q["last_price"], (q.get("ohlc") or {}).get("close"), ts, self.name)
                )
        return out


def _epoch(n: int) -> datetime | None:
    return datetime.fromtimestamp(n, UTC) if n else None


def _local(v: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(v).replace(tzinfo=IST).astimezone(UTC) if v else None
    except ValueError:
        return None
