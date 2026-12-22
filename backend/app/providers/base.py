"""Provider contracts. A provider is any class that implements one or more of these capabilities.

Rules every adapter follows:
- Return only what the provider sent. A missing field is None, never a guess.
- Raise a typed error; the registry decides whether to fail over.
- Respect the provider's published rate limits before sending, not after a 429.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import deque
from collections.abc import AsyncIterator, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol, runtime_checkable

import httpx
import orjson

from ..domain import Candle, Contract, Flow, GlobalQuote, IndexCode, OptionChain, Tick

log = logging.getLogger(__name__)


class ProviderError(Exception):
    """The provider answered with an error or something we cannot read."""


class AuthRequired(ProviderError):
    """Missing or expired credentials. Needs a person."""


class RateLimited(ProviderError):
    pass


class NotSupported(ProviderError):
    pass


class RateLimiter:
    """Sliding-window limiter over several windows at once, e.g. 50/s and 500/min and 2000/30min."""

    def __init__(self, *windows: tuple[int, float]):
        self.windows = [(n, w, deque[float]()) for n, w in windows]
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                wait = 0.0
                for limit, window, hits in self.windows:
                    while hits and now - hits[0] >= window:
                        hits.popleft()
                    if len(hits) >= limit:
                        wait = max(wait, window - (now - hits[0]))
                if wait <= 0:
                    for _, _, hits in self.windows:
                        hits.append(now)
                    return
                await asyncio.sleep(wait + 0.005)


class Http:
    """JSON over HTTP with limits, retries for transient failures only, and typed errors."""

    def __init__(self, base_url: str, *, limiter: RateLimiter | None = None, timeout: float = 10.0):
        self.base_url = base_url
        self.limiter = limiter
        self.client = httpx.AsyncClient(timeout=timeout, follow_redirects=True, http2=False)

    async def close(self) -> None:
        await self.client.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | list[tuple[str, Any]] | None = None,
        headers: Mapping[str, str] | None = None,
        json: Any = None,
        data: Any = None,
        limiter: RateLimiter | None = None,
        retries: int = 2,
    ) -> httpx.Response:
        url = path if path.startswith("http") else self.base_url + path
        attempt = 0
        while True:
            lim = limiter or self.limiter
            if lim:
                await lim.acquire()
            try:
                r = await self.client.request(method, url, params=params, headers=headers, json=json, data=data)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                if method == "GET" and attempt < retries:
                    await self._backoff(attempt)
                    attempt += 1
                    continue
                raise ProviderError(f"{type(e).__name__} calling {httpx.URL(url).host}") from e
            if r.status_code in (401, 403):
                raise AuthRequired(f"{httpx.URL(url).host} refused the credentials ({r.status_code}): {_msg(r)}")
            if r.status_code == 429 or r.status_code >= 500:
                if method == "GET" and attempt < retries:
                    await self._backoff(attempt, r.headers.get("retry-after"))
                    attempt += 1
                    continue
                err = RateLimited if r.status_code == 429 else ProviderError
                raise err(f"{httpx.URL(url).host} {r.status_code}: {_msg(r)}")
            if r.status_code >= 400:
                raise ProviderError(f"{httpx.URL(url).host} {r.status_code}: {_msg(r)}")
            return r

    async def get_json(self, path: str, **kw: Any) -> Any:
        r = await self.request("GET", path, **kw)
        try:
            return orjson.loads(r.content)
        except orjson.JSONDecodeError as e:
            raise ProviderError(f"{httpx.URL(str(r.url)).host} sent something that is not JSON") from e

    @staticmethod
    async def _backoff(attempt: int, retry_after: str | None = None) -> None:
        delay = 0.4 * 2**attempt + random.random() * 0.2
        if retry_after and retry_after.isdigit():
            delay = min(float(retry_after), 30.0)
        await asyncio.sleep(delay)


def _msg(r: httpx.Response) -> str:
    """The provider's own error text, trimmed. Never includes our request headers."""
    try:
        d = orjson.loads(r.content)
        if isinstance(d, dict):
            errs = d.get("errors")
            if isinstance(errs, list) and errs and isinstance(errs[0], dict):
                return str(errs[0].get("message") or errs[0].get("errorCode"))[:200]
            err = d.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err.get("displayMessage") or err.get("code"))[:200]
            return str(d.get("message") or err or "")[:200]
    except orjson.JSONDecodeError:
        pass
    return ""


@dataclass(frozen=True, slots=True)
class Subscription:
    """What the live feed must cover. `options` are contracts for the active expiries around the money."""

    indices: tuple[IndexCode, ...]
    futures: tuple[Contract, ...] = ()
    options: tuple[Contract, ...] = ()
    vix: bool = True


@runtime_checkable
class LiveFeed(Protocol):
    name: str

    def stream(self, sub: Subscription) -> AsyncIterator[list[Tick]]:
        """Yield batches of ticks until the connection drops (raise) or the consumer stops."""
        ...


@runtime_checkable
class CandleSource(Protocol):
    name: str

    async def candles(
        self, key: str, tf: str, start: datetime, end: datetime, contract: Contract | None = None
    ) -> list[Candle]: ...


@runtime_checkable
class ContractSource(Protocol):
    name: str

    async def contracts(self) -> list[Contract]: ...


@runtime_checkable
class ChainSource(Protocol):
    name: str

    async def chain(self, index: IndexCode, expiry: date, contracts: Iterable[Contract]) -> OptionChain: ...


@runtime_checkable
class ExpiredOptions(Protocol):
    name: str

    async def expired_expiries(self, index: IndexCode, year: int) -> list[date]: ...

    async def expired_contracts(self, index: IndexCode, expiry: date) -> list[Contract]: ...

    async def expired_candles(self, contract: Contract, tf: str, start: datetime, end: datetime) -> list[Candle]: ...


@runtime_checkable
class GlobalSource(Protocol):
    name: str

    async def global_quotes(self) -> list[GlobalQuote]: ...


@runtime_checkable
class InstitutionalSource(Protocol):
    name: str

    async def flows(self, since: date) -> list[Flow]: ...


@runtime_checkable
class CalendarSource(Protocol):
    name: str

    async def holidays(self) -> list[dict[str, Any]]: ...
