"""Hugging Face Inference Providers, through the router's OpenAI-compatible API.

For each model the router lists several hosts with live status, price, speed and whether they enforce a JSON schema.
We pick a host ourselves, prefer one that enforces the schema, and move to the next when one fails. Every call is
logged with its time and cost, and a daily budget stops the spending.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import orjson

log = logging.getLogger(__name__)
THINK = re.compile(r"<think>.*?</think>", re.S | re.I)


class ModelError(Exception):
    """The model could not give a usable answer. `kind`: auth, credits, budget, timeout, bad_output, unavailable."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True, slots=True)
class Host:
    provider: str
    schema: bool
    price_in: float  # USD per million tokens
    price_out: float
    first_token_ms: float
    tokens_per_s: float
    context: int

    def seconds(self, out_tokens: int) -> float:
        return self.first_token_ms / 1000 + out_tokens / max(self.tokens_per_s, 5.0)


@dataclass(slots=True)
class Call:
    model: str
    purpose: str
    provider: str = ""
    ok: bool = False
    error: str = ""
    latency_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    parsed: Any = None
    tried: list[str] = field(default_factory=list)


def extract_json(text: str) -> Any:
    """The first complete JSON object in a reply, ignoring reasoning blocks and code fences."""
    t = THINK.sub("", text)
    if "</think>" in t:
        t = t.rsplit("</think>", 1)[1]
    start = t.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(t)):
            ch = t[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return orjson.loads(t[start : i + 1])
                    except orjson.JSONDecodeError:
                        break
        start = t.find("{", start + 1)
    raise ValueError("no JSON object in the reply")


class HuggingFace:
    def __init__(
        self,
        token: str,
        base_url: str,
        *,
        budget_usd: float,
        spent_today: Callable[[], Awaitable[float]],
        record: Callable[[Call], Awaitable[None]],
        bill_to: str = "",
    ):
        headers = {"Authorization": f"Bearer {token}"}
        if bill_to:
            # Bill a Hugging Face organization instead of the personal account, e.g. one paid through AWS Marketplace.
            headers["X-HF-Bill-To"] = bill_to
        self.http = httpx.AsyncClient(base_url=base_url, headers=headers, timeout=30.0)
        self.budget, self._spent, self._record = budget_usd, spent_today, record
        self.catalog: dict[str, list[Host]] = {}
        self.catalog_at = 0.0

    async def close(self) -> None:
        await self.http.aclose()

    async def refresh(self) -> None:
        r = await self.http.get("/models")
        if r.status_code in (401, 403):
            raise ModelError("auth", "Hugging Face refused the token")
        if r.status_code != 200:
            raise ModelError("unavailable", f"model list returned {r.status_code}")
        out: dict[str, list[Host]] = {}
        for m in r.json().get("data") or []:
            hosts = []
            for p in m.get("providers") or []:
                if p.get("status") != "live":
                    continue
                pr = p.get("pricing") or {}
                hosts.append(
                    Host(
                        str(p.get("provider")), bool(p.get("supports_structured_output")), float(pr.get("input") or 0),
                        float(pr.get("output") or 0), float(p.get("first_token_latency_ms") or 2000), float(p.get("throughput") or 30),
                        int(p.get("context_length") or 0),
                    )
                )
            out[str(m.get("id"))] = hosts
        if not out:
            raise ModelError("unavailable", "model list was empty")
        self.catalog, self.catalog_at = out, time.monotonic()

    def hosts(self, model: str, out_tokens: int) -> list[Host]:
        """Best first: enforces the schema, then fastest for the expected reply length."""
        name, _, pinned = model.partition(":")
        hs = self.catalog.get(name, [])
        if pinned:
            return [h for h in hs if h.provider == pinned] or [Host(pinned, False, 0, 0, 2000, 30, 0)]
        return sorted(hs, key=lambda h: (not h.schema, h.seconds(out_tokens)))

    async def ask(
        self, *, model: str, purpose: str, system: str, user: str, schema: dict[str, Any], name: str = "reply", max_tokens: int = 4000,
        deadline_s: float = 60.0, temperature: float = 0.2,
    ) -> Call:
        """One structured answer. Tries up to three hosts inside the deadline. Raises ModelError; every attempt is logged."""
        if await self._spent() >= self.budget:
            raise ModelError("budget", f"today's model budget of ${self.budget:.2f} is used up")
        if not self.catalog or time.monotonic() - self.catalog_at > 3600:
            try:
                await self.refresh()
            except (ModelError, httpx.HTTPError) as e:
                if not self.catalog:
                    raise e if isinstance(e, ModelError) else ModelError("unavailable", type(e).__name__) from e
        hosts = self.hosts(model, 1200)
        if not hosts:
            raise ModelError("unavailable", f"{model} has no live host on Hugging Face right now")
        call = Call(model=model.partition(":")[0], purpose=purpose)
        t0 = time.monotonic()
        last: ModelError | None = None
        for h in hosts[:3]:
            left = deadline_s - (time.monotonic() - t0)
            if left < 3:
                last = last or ModelError("timeout", f"no answer within {deadline_s:.0f}s")
                break
            call.provider = h.provider
            call.tried.append(h.provider)
            try:
                await self._attempt(call, h, system, user, schema, name, max_tokens, left, temperature)
                call.ok, call.error = True, ""
                call.latency_ms = int((time.monotonic() - t0) * 1000)
                await self._record(call)
                return call
            except ModelError as e:
                last = e
                log.warning("%s via %s: %s", call.model, h.provider, e)
                if e.kind in ("auth", "credits"):
                    break  # another host will not fix the account
        call.latency_ms = int((time.monotonic() - t0) * 1000)
        call.error = f"{last.kind}: {last}" if last else "failed"
        await self._record(call)
        raise last or ModelError("unavailable", "no host answered")

    async def _attempt(
        self, call: Call, h: Host, system: str, user: str, schema: dict[str, Any], name: str, max_tokens: int, left: float, temperature: float
    ) -> None:
        ask = system if h.schema else f"{system}\n\nReply with one JSON object and nothing else. It must match this JSON schema:\n{orjson.dumps(schema).decode()}"
        body: dict[str, Any] = {
            "model": f"{call.model}:{h.provider}", "max_tokens": max_tokens, "temperature": temperature, "stream": False,
            "messages": [{"role": "system", "content": ask}, {"role": "user", "content": user}],
        }
        if h.schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}}
        try:
            r = await self.http.post("/chat/completions", json=body, timeout=httpx.Timeout(left, connect=10.0))
        except httpx.TimeoutException as e:
            raise ModelError("timeout", f"no answer within {left:.0f}s") from e
        except httpx.HTTPError as e:
            raise ModelError("unavailable", type(e).__name__) from e
        if r.status_code == 402:
            raise ModelError("credits", "Hugging Face credits are used up")
        if r.status_code in (401, 403):
            raise ModelError("auth", "Hugging Face refused the token (it needs the Inference Providers permission)")
        if r.status_code != 200:
            raise ModelError("unavailable", f"HTTP {r.status_code}: {r.text[:160]}")
        try:
            d = r.json()
            choice = d["choices"][0]
            content = choice["message"].get("content") or ""
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise ModelError("bad_output", "reply had an unexpected shape") from e
        u = d.get("usage") or {}
        tin, tout = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
        call.tokens_in += tin
        call.tokens_out += tout
        call.cost_usd += tin / 1e6 * h.price_in + tout / 1e6 * h.price_out
        if choice.get("finish_reason") == "length":
            raise ModelError("bad_output", "the answer was cut off")
        try:
            call.parsed = extract_json(content)
        except ValueError as e:
            raise ModelError("bad_output", str(e)) from e
