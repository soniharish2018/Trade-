import httpx
import orjson
import pytest

from app.brain.hf import HuggingFace, ModelError, extract_json

CATALOG = {"data": [{"id": "org/model", "providers": [
    {"provider": "slowschema", "status": "live", "pricing": {"input": 1.0, "output": 4.0}, "supports_structured_output": True,
     "first_token_latency_ms": 900, "throughput": 40, "context_length": 128000},
    {"provider": "fast", "status": "live", "pricing": {"input": 0.5, "output": 2.0}, "supports_structured_output": False,
     "first_token_latency_ms": 200, "throughput": 200, "context_length": 128000},
    {"provider": "down", "status": "offline", "pricing": {}, "supports_structured_output": True},
]}]}


def make(handler, budget=5.0, spent=0.0):
    calls = []

    async def spent_today():
        return spent

    async def record(c):
        calls.append(c)

    hf = HuggingFace("tok", "http://hf/v1", budget_usd=budget, spent_today=spent_today, record=record)
    hf.http = httpx.AsyncClient(base_url="http://hf/v1", transport=httpx.MockTransport(handler))
    return hf, calls


def reply(content, usage=(1000, 200), finish="stop"):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": finish}],
                                     "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]}})


SCHEMA = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"], "additionalProperties": False}


async def test_prefers_schema_host_and_fails_over():
    seen = []

    def h(req):
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json=CATALOG)
        body = orjson.loads(req.content)
        seen.append((body["model"], "response_format" in body))
        if body["model"].endswith(":slowschema"):
            return httpx.Response(503, text="overloaded")
        return reply('<think>hmm {"a": 0}</think>{"a": 7}')

    hf, calls = make(h)
    c = await hf.ask(model="org/model", purpose="scout", system="s", user="u", schema=SCHEMA)
    assert c.parsed == {"a": 7} and c.provider == "fast" and c.tried == ["slowschema", "fast"]
    assert seen == [("org/model:slowschema", True), ("org/model:fast", False)]  # no schema support: schema goes in the prompt
    assert c.cost_usd == pytest.approx(1000 / 1e6 * 0.5 + 200 / 1e6 * 2.0)
    assert len(calls) == 1 and calls[0].ok


async def test_out_of_credits_stops_without_trying_other_hosts():
    n = []

    def h(req):
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json=CATALOG)
        n.append(1)
        return httpx.Response(402, json={"error": "payment required"})

    hf, calls = make(h)
    with pytest.raises(ModelError) as e:
        await hf.ask(model="org/model", purpose="scout", system="s", user="u", schema=SCHEMA)
    assert e.value.kind == "credits" and len(n) == 1 and not calls[0].ok


async def test_budget_and_truncation():
    def h(req):
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json=CATALOG)
        return reply('{"a": 1', finish="length")

    hf, _ = make(h, budget=1.0, spent=1.0)
    with pytest.raises(ModelError) as e:
        await hf.ask(model="org/model", purpose="scout", system="s", user="u", schema=SCHEMA)
    assert e.value.kind == "budget"
    hf, _ = make(h)
    with pytest.raises(ModelError) as e:
        await hf.ask(model="org/model:fast", purpose="scout", system="s", user="u", schema=SCHEMA)
    assert e.value.kind == "bad_output"


async def test_bills_an_organization_when_asked():
    seen = {}

    def h(req):
        seen["bill"] = req.headers.get("x-hf-bill-to")
        return httpx.Response(200, json=CATALOG)

    async def zero():
        return 0.0

    async def rec(c):
        pass

    hf = HuggingFace("tok", "http://hf/v1", budget_usd=1, spent_today=zero, record=rec, bill_to="my-org")
    hf.http = httpx.AsyncClient(base_url="http://hf/v1", headers=dict(hf.http.headers), transport=httpx.MockTransport(h))
    await hf.refresh()
    assert seen["bill"] == "my-org"


def test_extract_json_edge_cases():
    assert extract_json('```json\n{"x": "a } b", "y": [1, {"z": 2}]}\n```') == {"x": "a } b", "y": [1, {"z": 2}]}
    assert extract_json('Sure! {"bad": } then {"ok": true}') == {"ok": True}
    with pytest.raises(ValueError):
        extract_json("no json here")
