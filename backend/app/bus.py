"""In-process state and fan-out.

The engine and the API run in one process on purpose: a trading service with fewer moving parts has fewer ways to lose
track of a position. Anything that must survive a restart (orders, trades, decisions, bars, news) is in PostgreSQL.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import orjson


def dumps(v: Any) -> bytes:
    def default(o: Any) -> Any:
        if is_dataclass(o) and not isinstance(o, type):
            return asdict(o)
        if isinstance(o, (datetime, date)):
            return o.isoformat()
        if isinstance(o, set):
            return sorted(o)
        if isinstance(o, Decimal):
            return float(o)
        raise TypeError(type(o))

    return orjson.dumps(v, default=default, option=orjson.OPT_SERIALIZE_NUMPY | orjson.OPT_NON_STR_KEYS)


class Bus:
    def __init__(self) -> None:
        self._state: dict[str, Any] = {}
        self._listeners: set[asyncio.Queue[tuple[str, bytes]]] = set()
        self._health: dict[str, dict[str, Any]] = {}

    # -- live fan-out: encoded once, shared by every connected phone
    async def publish(self, kind: str, data: Any) -> None:
        if not self._listeners:
            return
        msg = (kind, dumps({"type": kind, "data": data}))
        for q in list(self._listeners):
            if q.full():  # a phone on a bad connection: drop its oldest message, never slow the engine
                q.get_nowait()
            q.put_nowait(msg)

    async def listen(self) -> AsyncIterator[tuple[str, bytes]]:
        q: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue(maxsize=400)
        self._listeners.add(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._listeners.discard(q)

    @property
    def listeners(self) -> int:
        return len(self._listeners)

    # -- latest values
    async def set_state(self, name: str, data: Any) -> None:
        self._state[name] = data

    def get(self, name: str, default: Any = None) -> Any:
        return self._state.get(name, default)

    # -- provider health, shown in the app
    async def health(self, name: str, ok: bool, detail: str = "", **extra: Any) -> None:
        from .domain import utcnow

        now = utcnow()
        old = self._health.get(name, {})
        h = {"ok": ok, "detail": detail[:400], "checked_at": now, "last_ok_at": now if ok else old.get("last_ok_at")} | extra
        self._health[name] = h
        if old.get("ok") != ok:
            await self.publish("health", {"name": name} | h)

    def health_all(self) -> dict[str, dict[str, Any]]:
        return dict(sorted(self._health.items()))
