"""Orders. `KiteBroker` sends them to Zerodha, `UpstoxBroker` to Upstox; `PaperBroker` fills them against the live
bid and offer.

Both speak the same small language, so paper and live trades run through exactly the same desk code.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
import orjson

from ..domain import Tick
from ..providers.base import RateLimiter

log = logging.getLogger(__name__)
TICK = 0.05


class OrderRejected(Exception):
    """The broker said no. Nothing was placed."""

    def __init__(self, message: str, kind: str = "order"):
        super().__init__(message)
        self.kind = kind  # order / auth / ip / margin


class OrderUnknown(Exception):
    """No clear answer. The order may or may not exist; look it up by tag before doing anything else."""


@dataclass(slots=True)
class NewOrder:
    exchange: str
    symbol: str  # Kite trading symbol, without the exchange
    key: str  # live-price key, for paper fills
    side: str  # BUY / SELL
    qty: int
    order_type: str  # LIMIT / SL / MARKET
    tag: str
    price: float | None = None
    trigger: float | None = None
    instrument: str = ""  # the broker's own instrument key (Upstox needs it; Zerodha goes by symbol)


@dataclass(slots=True)
class OrderState:
    broker_id: str
    status: str  # PENDING / OPEN / TRIGGER_PENDING / COMPLETE / CANCELLED / REJECTED
    qty: int
    filled: int
    avg_price: float | None
    order_type: str = ""
    side: str = ""
    symbol: str = ""
    tag: str | None = None
    message: str = ""

    @property
    def done(self) -> bool:
        return self.status in ("COMPLETE", "CANCELLED", "REJECTED")


class Broker(Protocol):
    mode: str

    async def close(self) -> None: ...
    async def place(self, o: NewOrder) -> str: ...
    async def modify(
        self, broker_id: str, *, order_type: str, qty: int, price: float | None = None, trigger: float | None = None
    ) -> None: ...
    async def cancel(self, broker_id: str) -> None: ...
    async def order(self, broker_id: str) -> OrderState: ...
    async def find(self, tag: str) -> OrderState | None: ...
    async def net_qty(self, exchange: str, symbol: str, instrument: str = "") -> int | None: ...
    async def sold_elsewhere(self, exchange: str, symbol: str, own: set[str], instrument: str = "") -> tuple[int, float] | None: ...
    async def funds(self) -> float: ...


def tick_down(x: float) -> float:
    return round(int(round(x / TICK, 6)) * TICK, 2)


def tick_up(x: float) -> float:
    n = round(x / TICK, 6)
    return round((int(n) + (n > int(n))) * TICK, 2)


STATUS = {"COMPLETE": "COMPLETE", "REJECTED": "REJECTED", "CANCELLED": "CANCELLED", "CANCELLED AMO": "CANCELLED", "OPEN": "OPEN",
          "TRIGGER PENDING": "TRIGGER_PENDING"}
# Kite answers these only when it has decided against the request.
FINAL_ERRORS = {"InputException", "OrderException", "MarginException", "HoldingException", "TokenException", "PermissionException", "UserException"}


class KiteBroker:
    """Zerodha rules that shape this class (in force since 1 April 2026): order requests must come from the static IP
    registered in the Kite developer console, at most 10 a second, and market orders must carry market protection."""

    mode = "LIVE"
    product = "MIS"  # intraday: Zerodha squares it off itself if everything on our side fails

    def __init__(self, api_key: str, token: Callable[[], Awaitable[str | None]], base_url: str, ipv4_only: bool = True):
        self.api_key, self._token = api_key, token
        # Zerodha matches the sender's IP with the whitelist exactly. A machine that also has IPv6 (home Wi-Fi, many
        # cloud servers) may send from a changing IPv6 address instead, so orders leave over IPv4 unless told otherwise.
        transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0") if ipv4_only else None
        self.http = httpx.AsyncClient(base_url=base_url, timeout=httpx.Timeout(8.0, connect=5.0), transport=transport)
        self.limit = RateLimiter((5, 1.0), (180, 60.0))

    async def close(self) -> None:
        await self.http.aclose()

    async def _call(self, method: str, path: str, data: dict[str, Any] | None = None) -> Any:
        token = await self._token()
        if not token:
            raise OrderRejected("Zerodha login needed for today", "auth")
        await self.limit.acquire()
        headers = {"X-Kite-Version": "3", "Authorization": f"token {self.api_key}:{token}"}
        try:
            r = await self.http.request(method, path, data=data, headers=headers)
        except httpx.ConnectError as e:
            raise OrderRejected("could not reach Zerodha", "network") from e  # nothing was sent
        except httpx.HTTPError as e:
            raise OrderUnknown(f"{type(e).__name__} on {method} {path}") from e
        try:
            d = orjson.loads(r.content)
        except orjson.JSONDecodeError as e:
            raise OrderUnknown(f"Zerodha sent HTTP {r.status_code} without a readable body") from e
        if d.get("status") == "success":
            return d.get("data")
        kind, msg = d.get("error_type") or "", str(d.get("message") or f"HTTP {r.status_code}")
        if kind in FINAL_ERRORS or r.status_code in (400, 403, 429):
            k = "auth" if kind == "TokenException" else "ip" if " ip" in f" {msg.lower()}" else "margin" if kind == "MarginException" else "order"
            raise OrderRejected(msg, k)
        raise OrderUnknown(f"{kind or r.status_code}: {msg}")

    async def place(self, o: NewOrder) -> str:
        data: dict[str, Any] = {
            "exchange": o.exchange, "tradingsymbol": o.symbol, "transaction_type": o.side, "quantity": o.qty, "product": self.product,
            "order_type": o.order_type, "validity": "DAY", "tag": o.tag,
        }
        if o.price is not None:
            data["price"] = f"{o.price:.2f}"
        if o.trigger is not None:
            data["trigger_price"] = f"{o.trigger:.2f}"
        if o.order_type == "MARKET":
            data["market_protection"] = -1
        return str((await self._call("POST", "/orders/regular", data))["order_id"])

    async def modify(self, broker_id: str, *, order_type: str, qty: int, price: float | None = None, trigger: float | None = None) -> None:
        data: dict[str, Any] = {"order_type": order_type, "quantity": qty, "validity": "DAY"}
        if price is not None:
            data["price"] = f"{price:.2f}"
        if trigger is not None:
            data["trigger_price"] = f"{trigger:.2f}"
        if order_type == "MARKET":
            data["market_protection"] = -1
        await self._call("PUT", f"/orders/regular/{broker_id}", data)

    async def cancel(self, broker_id: str) -> None:
        await self._call("DELETE", f"/orders/regular/{broker_id}")

    async def _book(self) -> list[dict[str, Any]]:
        return await self._call("GET", "/orders") or []

    async def order(self, broker_id: str) -> OrderState:
        rows = await self._call("GET", f"/orders/{broker_id}")
        if not rows:
            raise OrderUnknown(f"order {broker_id} not found")
        return order_state(rows[-1])  # history, oldest first

    async def find(self, tag: str) -> OrderState | None:
        hit = next((r for r in await self._book() if r.get("tag") == tag or tag in (r.get("tags") or [])), None)
        return order_state(hit) if hit else None

    async def net_qty(self, exchange: str, symbol: str, instrument: str = "") -> int | None:
        rows = (await self._call("GET", "/portfolio/positions") or {}).get("net") or []
        return sum(int(r["quantity"]) for r in rows if r["exchange"] == exchange and r["tradingsymbol"] == symbol and r["product"] == self.product)

    async def sold_elsewhere(self, exchange: str, symbol: str, own: set[str], instrument: str = "") -> tuple[int, float] | None:
        """Quantity and average price of sales of this contract that the app did not make."""
        qty, value = 0, 0.0
        for r in await self._book():
            if (r["exchange"], r["tradingsymbol"], r["transaction_type"]) != (exchange, symbol, "SELL") or str(r["order_id"]) in own:
                continue
            f = int(r.get("filled_quantity") or 0)
            qty, value = qty + f, value + f * float(r.get("average_price") or 0)
        return (qty, value / qty) if qty else None

    async def funds(self) -> float:
        d = await self._call("GET", "/user/margins/equity") or {}
        return float(d.get("net") or 0)


def order_state(r: dict[str, Any]) -> OrderState:
    return OrderState(
        str(r["order_id"]), STATUS.get(str(r.get("status") or "").upper(), "PENDING"), int(r.get("quantity") or 0),
        int(r.get("filled_quantity") or 0), float(r["average_price"]) if r.get("average_price") else None, str(r.get("order_type") or ""),
        str(r.get("transaction_type") or ""), str(r.get("tradingsymbol") or ""), r.get("tag"), str(r.get("status_message") or ""),
    )


# Upstox reports these as lower-case words. Everything else ("put order req received", "validation pending",
# "open pending", "modify pending", "cancel pending", ...) is a step on the way and counts as PENDING.
UP_STATUS = {"complete": "COMPLETE", "rejected": "REJECTED", "cancelled": "CANCELLED", "cancelled after market order": "CANCELLED",
             "open": "OPEN", "trigger pending": "TRIGGER_PENDING"}


class UpstoxBroker:
    """Upstox rules that shape this class (in force since 1 April 2026): order requests must come from a static IP
    registered for the app, market orders carry market protection, and an algo registered with the exchange sends its
    name in X-Algo-Name. Orders go to the low-latency host; order book, positions and funds to the main one."""

    mode = "LIVE"
    product = "I"  # intraday: Upstox squares it off itself if everything on our side fails

    def __init__(self, token: Callable[[], Awaitable[str | None]], base_url: str, hft_url: str, algo_name: str = "",
                 ipv4_only: bool = True, transport: httpx.AsyncBaseTransport | None = None):
        self._token, self.algo_name = token, algo_name
        # The static IP is matched exactly; keep orders on IPv4 (see KiteBroker).
        if transport is None and ipv4_only:
            transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0")
        timeout = httpx.Timeout(8.0, connect=5.0)
        self.http = httpx.AsyncClient(base_url=base_url, timeout=timeout, transport=transport)
        self.hft = httpx.AsyncClient(base_url=hft_url, timeout=timeout, transport=transport)
        self.limit = RateLimiter((5, 1.0), (180, 60.0))

    async def close(self) -> None:
        await self.http.aclose()
        await self.hft.aclose()

    async def _call(self, client: httpx.AsyncClient, method: str, path: str, *, params: dict[str, Any] | None = None,
                    body: dict[str, Any] | None = None) -> Any:
        token = await self._token()
        if not token:
            raise OrderRejected("Upstox login needed for today", "auth")
        await self.limit.acquire()
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if self.algo_name and client is self.hft:
            headers["X-Algo-Name"] = self.algo_name
        try:
            r = await client.request(method, path, params=params, content=orjson.dumps(body) if body is not None else None, headers=headers)
        except httpx.ConnectError as e:
            raise OrderRejected("could not reach Upstox", "network") from e  # nothing was sent
        except httpx.HTTPError as e:
            raise OrderUnknown(f"{type(e).__name__} on {method} {path}") from e
        try:
            d = orjson.loads(r.content)
        except orjson.JSONDecodeError as e:
            raise OrderUnknown(f"Upstox sent HTTP {r.status_code} without a readable body") from e
        if r.status_code < 400 and d.get("status") == "success":
            return d.get("data")
        errs = d.get("errors") if isinstance(d.get("errors"), list) else []
        first = errs[0] if errs and isinstance(errs[0], dict) else {}
        code = str(first.get("errorCode") or first.get("error_code") or "")
        msg = str(first.get("message") or d.get("message") or f"HTTP {r.status_code}")
        if r.status_code >= 500 or r.status_code == 408:
            raise OrderUnknown(f"{code or r.status_code}: {msg}")
        low = msg.lower()
        auth = r.status_code == 401 or code == "UDAPI100050" or "invalid token" in low or "access token" in low
        kind = ("auth" if auth else "ip" if "static ip" in low or " ip " in f" {low} "
                else "margin" if "margin" in low or "insufficient" in low or "funds" in low else "order")
        raise OrderRejected(msg, kind)

    @staticmethod
    def _px(x: float | None) -> float:
        return round(x, 2) if x is not None else 0.0

    async def place(self, o: NewOrder) -> str:
        if not o.instrument:
            raise OrderRejected(f"no Upstox instrument key for {o.symbol}")
        body: dict[str, Any] = {
            "quantity": o.qty, "product": self.product, "validity": "DAY", "price": self._px(o.price), "tag": o.tag,
            "instrument_token": o.instrument, "order_type": o.order_type, "transaction_type": o.side, "disclosed_quantity": 0,
            "trigger_price": self._px(o.trigger), "is_amo": False, "slice": False,
        }
        if o.order_type in ("MARKET", "SL-M"):
            body["market_protection"] = -1
        d = await self._call(self.hft, "POST", "/v3/order/place", body=body) or {}
        ids = d.get("order_ids") or ([d["order_id"]] if d.get("order_id") else [])
        if not ids:
            raise OrderUnknown("Upstox accepted the order but sent no order id")
        return str(ids[0])

    async def modify(self, broker_id: str, *, order_type: str, qty: int, price: float | None = None, trigger: float | None = None) -> None:
        if (price is None and order_type in ("LIMIT", "SL")) or (trigger is None and order_type in ("SL", "SL-M")):
            cur = await self._details(broker_id)  # Upstox wants every field; keep what is not changing
            price = price if price is not None else float(cur.get("price") or 0)
            trigger = trigger if trigger is not None else float(cur.get("trigger_price") or 0)
        body: dict[str, Any] = {"order_id": broker_id, "quantity": qty, "validity": "DAY", "price": self._px(price if order_type != "MARKET" else None),
                                "order_type": order_type, "disclosed_quantity": 0, "trigger_price": self._px(trigger if order_type in ("SL", "SL-M") else None)}
        if order_type in ("MARKET", "SL-M"):
            body["market_protection"] = -1
        await self._call(self.hft, "PUT", "/v3/order/modify", body=body)

    async def cancel(self, broker_id: str) -> None:
        await self._call(self.hft, "DELETE", "/v3/order/cancel", params={"order_id": broker_id})

    async def _details(self, broker_id: str) -> dict[str, Any]:
        d = await self._call(self.http, "GET", "/v2/order/details", params={"order_id": broker_id})
        if isinstance(d, list):  # some versions answer with the history, oldest first
            d = d[-1] if d else None
        if not d:
            raise OrderUnknown(f"order {broker_id} not found")
        return d

    async def _book(self) -> list[dict[str, Any]]:
        return await self._call(self.http, "GET", "/v2/order/retrieve-all") or []

    async def order(self, broker_id: str) -> OrderState:
        return upstox_state(await self._details(broker_id))

    async def find(self, tag: str) -> OrderState | None:
        hit = next((r for r in await self._book() if r.get("tag") == tag), None)
        return upstox_state(hit) if hit else None

    @staticmethod
    def _same(r: dict[str, Any], symbol: str, instrument: str) -> bool:
        if instrument:
            return r.get("instrument_token") == instrument or r.get("instrument_key") == instrument
        return (r.get("trading_symbol") or r.get("tradingsymbol")) == symbol

    async def net_qty(self, exchange: str, symbol: str, instrument: str = "") -> int | None:
        rows = await self._call(self.http, "GET", "/v2/portfolio/short-term-positions") or []
        return sum(int(r.get("quantity") or 0) for r in rows if self._same(r, symbol, instrument) and r.get("product") == self.product)

    async def sold_elsewhere(self, exchange: str, symbol: str, own: set[str], instrument: str = "") -> tuple[int, float] | None:
        qty, value = 0, 0.0
        for r in await self._book():
            if r.get("transaction_type") != "SELL" or not self._same(r, symbol, instrument) or str(r.get("order_id")) in own:
                continue
            f = int(r.get("filled_quantity") or 0)
            qty, value = qty + f, value + f * float(r.get("average_price") or 0)
        return (qty, value / qty) if qty else None

    async def funds(self) -> float:
        d = await self._call(self.http, "GET", "/v2/user/get-funds-and-margin", params={"segment": "SEC"}) or {}
        return float((d.get("equity") or {}).get("available_margin") or 0)


def upstox_state(r: dict[str, Any]) -> OrderState:
    return OrderState(
        str(r.get("order_id") or ""), UP_STATUS.get(str(r.get("status") or "").lower(), "PENDING"), int(r.get("quantity") or 0),
        int(r.get("filled_quantity") or 0), float(r["average_price"]) if r.get("average_price") else None, str(r.get("order_type") or ""),
        str(r.get("transaction_type") or ""), str(r.get("trading_symbol") or r.get("tradingsymbol") or ""), r.get("tag"),
        str(r.get("status_message") or ""),
    )


@dataclass(slots=True)
class _Paper:
    id: str
    o: NewOrder
    status: str
    filled: int = 0
    avg: float = 0.0
    triggered: bool = False


class PaperBroker:
    """Fills only at prices that were really on offer: buys at the live offer, sells at the live bid."""

    mode = "PAPER"

    def __init__(self, quote: Callable[[str], Tick | None], capital: float = 1_000_000.0):
        self.quote = quote
        self.capital = capital
        self.book: dict[str, _Paper] = {}
        self._ids = itertools.count(1)

    async def close(self) -> None:
        return None

    async def place(self, o: NewOrder) -> str:
        p = _Paper(f"P{next(self._ids)}-{o.tag}", o, "TRIGGER_PENDING" if o.order_type == "SL" else "OPEN")
        self.book[p.id] = p
        self._match(p)
        return p.id

    async def modify(self, broker_id: str, *, order_type: str, qty: int, price: float | None = None, trigger: float | None = None) -> None:
        p = self.book[broker_id]
        if p.status in ("COMPLETE", "CANCELLED"):
            raise OrderRejected("order is already finished")
        p.o.order_type, p.o.qty = order_type, qty
        p.o.price = price if price is not None else p.o.price
        p.o.trigger = trigger if trigger is not None else p.o.trigger
        p.status, p.triggered = ("TRIGGER_PENDING", False) if order_type == "SL" else ("OPEN", False)
        self._match(p)

    async def cancel(self, broker_id: str) -> None:
        p = self.book[broker_id]
        if p.status == "COMPLETE":
            raise OrderRejected("order is already finished")
        p.status = "CANCELLED"

    def _match(self, p: _Paper) -> None:
        q = self.quote(p.o.key)
        if q is None or p.status in ("COMPLETE", "CANCELLED"):
            return
        if p.o.order_type == "SL" and not p.triggered:
            if p.o.trigger is None or q.ltp > p.o.trigger:
                return
            p.triggered, p.status = True, "OPEN"
        px = q.ask if p.o.side == "BUY" else q.bid
        if not px:
            return
        limit = None if p.o.order_type == "MARKET" else p.o.price
        if limit is not None and (px > limit if p.o.side == "BUY" else px < limit):
            return
        p.status, p.filled, p.avg = "COMPLETE", p.o.qty, px

    def on_tick(self, t: Tick) -> None:
        for p in self.book.values():
            if p.o.key == t.key and p.status in ("OPEN", "TRIGGER_PENDING"):
                self._match(p)

    async def order(self, broker_id: str) -> OrderState:
        p = self.book.get(broker_id)
        if p is None:
            raise OrderUnknown("paper order was lost in a restart")
        self._match(p)
        return OrderState(p.id, p.status, p.o.qty, p.filled, p.avg or None, p.o.order_type, p.o.side, p.o.symbol, p.o.tag)

    async def find(self, tag: str) -> OrderState | None:
        p = next((x for x in self.book.values() if x.o.tag == tag), None)
        return await self.order(p.id) if p else None

    async def net_qty(self, exchange: str, symbol: str, instrument: str = "") -> int | None:
        return None  # nothing to reconcile against

    async def sold_elsewhere(self, exchange: str, symbol: str, own: set[str], instrument: str = "") -> tuple[int, float] | None:
        return None

    async def funds(self) -> float:
        return self.capital
