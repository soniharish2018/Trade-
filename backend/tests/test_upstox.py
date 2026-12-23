"""Upstox as the broker: order client, daily login, session expiry and settings."""

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import httpx
import orjson
import pytest

from app.config import Settings
from app.kite_session import next_upstox_expiry
from app.providers.base import ProviderError
from app.providers.upstox import UpstoxAuth
from app.trading.broker import NewOrder, OrderRejected, OrderUnknown, UpstoxBroker

INST = "NSE_FO|43919"


async def token():
    return "day-token"


def upstox(handler, algo=""):
    return UpstoxBroker(token, "http://api", "http://hft", algo, transport=httpx.MockTransport(handler))


def ok(data):
    return httpx.Response(200, json={"status": "success", "data": data})


def fail(status, message, code="UDAPI1000"):
    return httpx.Response(status, json={"status": "error", "errors": [{"errorCode": code, "message": message}]})


async def test_place_sends_what_upstox_requires():
    seen = []

    def h(req):
        seen.append(req)
        return ok({"order_ids": ["250101000012345"]})

    b = upstox(h, algo="index-desk")
    oid = await b.place(NewOrder("NFO", "NIFTY 26000 CE 29 DEC 26", "k", "BUY", 130, "MARKET", "id1E2x3", instrument=INST))
    req = seen[-1]
    body = orjson.loads(req.content)
    assert oid == "250101000012345"
    assert (req.method, req.url.host, req.url.path) == ("POST", "hft", "/v3/order/place")
    assert body["instrument_token"] == INST and body["product"] == "I" and body["tag"] == "id1E2x3" and body["quantity"] == 130
    assert body["market_protection"] == -1 and body["slice"] is False and body["price"] == 0.0
    assert req.headers["authorization"] == "Bearer day-token" and req.headers["x-algo-name"] == "index-desk"

    await b.place(NewOrder("NFO", "X", "k", "SELL", 65, "SL", "t2", price=90.25, trigger=95.0, instrument=INST))
    body = orjson.loads(seen[-1].content)
    assert body["order_type"] == "SL" and body["trigger_price"] == 95.0 and body["price"] == 90.25 and "market_protection" not in body


async def test_place_without_instrument_key_is_refused_before_sending():
    b = upstox(lambda req: pytest.fail("nothing should be sent"))
    with pytest.raises(OrderRejected):
        await b.place(NewOrder("NFO", "X", "k", "BUY", 65, "LIMIT", "t", price=1.0))


async def test_modify_keeps_the_price_it_was_not_told_to_change():
    seen = []

    def h(req):
        seen.append(req)
        if req.url.path == "/v2/order/details":
            return ok({"order_id": "9", "status": "trigger pending", "price": 88.0, "trigger_price": 92.0, "quantity": 130})
        return ok({"order_id": "9"})

    b = upstox(h)
    await b.modify("9", order_type="SL", qty=65, trigger=93.5)
    body = orjson.loads(seen[-1].content)
    assert seen[-1].url.path == "/v3/order/modify" and seen[-1].method == "PUT"
    assert body == {"order_id": "9", "quantity": 65, "validity": "DAY", "price": 88.0, "order_type": "SL", "disclosed_quantity": 0, "trigger_price": 93.5}
    await b.modify("9", order_type="MARKET", qty=65)
    body = orjson.loads(seen[-1].content)
    assert body["price"] == 0.0 and body["trigger_price"] == 0.0 and body["market_protection"] == -1
    await b.cancel("9")
    assert seen[-1].method == "DELETE" and seen[-1].url.params["order_id"] == "9"


@pytest.mark.parametrize("response,exc,kind", [
    (fail(401, "Invalid token used to access API", "UDAPI100050"), OrderRejected, "auth"),
    (fail(403, "Access to this API is blocked due to static IP restrictions"), OrderRejected, "ip"),
    (fail(400, "Insufficient funds. Required margin is 9000"), OrderRejected, "margin"),
    (fail(400, "Invalid instrument_token"), OrderRejected, "order"),
    (fail(500, "Something went wrong"), OrderUnknown, None),
    (httpx.Response(502, text="<html>bad gateway</html>"), OrderUnknown, None),
])
async def test_errors_are_classified(response, exc, kind):
    b = upstox(lambda req: response)
    with pytest.raises(exc) as e:
        await b.place(NewOrder("NFO", "X", "k", "BUY", 65, "LIMIT", "t", price=1.0, instrument=INST))
    if kind:
        assert e.value.kind == kind


async def test_timeout_is_unknown_but_refused_connection_is_rejected():
    def slow(req):
        raise httpx.ReadTimeout("slow", request=req)

    def down(req):
        raise httpx.ConnectError("refused", request=req)

    o = NewOrder("NFO", "X", "k", "BUY", 65, "LIMIT", "t", price=1.0, instrument=INST)
    with pytest.raises(OrderUnknown):
        await upstox(slow).place(o)
    with pytest.raises(OrderRejected):
        await upstox(down).place(o)


async def test_no_login_means_no_request():
    async def none():
        return None

    b = UpstoxBroker(none, "http://api", "http://hft", transport=httpx.MockTransport(lambda req: pytest.fail("sent")))
    with pytest.raises(OrderRejected) as e:
        await b.place(NewOrder("NFO", "X", "k", "BUY", 65, "LIMIT", "t", price=1.0, instrument=INST))
    assert e.value.kind == "auth"


async def test_order_book_positions_and_funds():
    book = [
        {"order_id": "1", "tag": "abc", "status": "complete", "quantity": 65, "filled_quantity": 65, "average_price": 101.5, "order_type": "LIMIT",
         "transaction_type": "BUY", "trading_symbol": "NIFTY26D2926000CE", "instrument_token": INST},
        {"order_id": "2", "tag": None, "status": "complete", "quantity": 20, "filled_quantity": 20, "average_price": 110.0, "order_type": "MARKET",
         "transaction_type": "SELL", "trading_symbol": "NIFTY26D2926000CE", "instrument_token": INST},
        {"order_id": "3", "tag": "def", "status": "open pending", "quantity": 65, "filled_quantity": 0, "average_price": 0, "order_type": "SL",
         "transaction_type": "SELL", "trading_symbol": "OTHER", "instrument_token": "NSE_FO|1"},
    ]

    def h(req):
        if req.url.path == "/v2/order/retrieve-all":
            return ok(book)
        if req.url.path == "/v2/portfolio/short-term-positions":
            return ok([{"instrument_token": INST, "product": "I", "quantity": 45}, {"instrument_token": INST, "product": "D", "quantity": 100},
                       {"instrument_token": "NSE_FO|1", "product": "I", "quantity": 5}])
        if req.url.path == "/v2/user/get-funds-and-margin":
            assert req.url.params["segment"] == "SEC"
            return ok({"equity": {"available_margin": 15507.46, "used_margin": 0.8}})
        return fail(404, "no such path")

    b = upstox(h)
    st = await b.find("abc")
    assert st and st.status == "COMPLETE" and st.filled == 65 and st.avg_price == 101.5 and st.symbol == "NIFTY26D2926000CE"
    assert (await b.find("def")).status == "PENDING"
    assert await b.find("nope") is None
    assert await b.net_qty("NFO", "NIFTY26D2926000CE", INST) == 45
    assert await b.sold_elsewhere("NFO", "NIFTY26D2926000CE", {"1"}, INST) == (20, 110.0)
    assert await b.funds() == 15507.46


async def test_order_status_words():
    def h(req):
        return ok({"order_id": "5", "status": "trigger pending", "quantity": 65, "filled_quantity": 0, "average_price": 0.0, "order_type": "SL",
                   "transaction_type": "SELL", "trading_symbol": "X", "tag": "t"})

    st = await upstox(h).order("5")
    assert st.status == "TRIGGER_PENDING" and st.avg_price is None and not st.done


async def test_login_url_and_token_exchange():
    seen = {}

    def h(req):
        seen.update(parse_qs(req.content.decode()))
        return httpx.Response(200, json={"email": "a@b.c", "user_id": "AB1234", "user_name": "Harish", "access_token": "day-token", "broker": "UPSTOX"})

    a = UpstoxAuth("key", "secret", base_url="http://api", login_url="https://api.upstox.com/v2/login/authorization/dialog",
                   redirect_url="https://desk.example.com/api/upstox/callback")
    q = parse_qs(urlparse(a.login_url("s1")).query)
    assert q == {"response_type": ["code"], "client_id": ["key"], "redirect_uri": ["https://desk.example.com/api/upstox/callback"], "state": ["s1"]}
    a.http.client = httpx.AsyncClient(transport=httpx.MockTransport(h))
    assert await a.exchange("c0de") == ("day-token", "Harish")
    assert seen["grant_type"] == ["authorization_code"] and seen["code"] == ["c0de"] and seen["redirect_uri"] == ["https://desk.example.com/api/upstox/callback"]

    a.http.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: fail(400, "Invalid Auth code", "UDAPI100057")))
    with pytest.raises(ProviderError, match="Invalid Auth code"):
        await a.exchange("bad")


@pytest.mark.parametrize("ist,expected_utc", [
    ("2026-12-23 09:00", "2026-12-23 21:55"),  # 03:25 IST the next morning
    ("2026-12-23 22:30", "2026-12-23 21:55"),
    ("2026-12-24 02:30", "2026-12-23 21:55"),  # a token made after midnight still ends at 03:30 that same morning
    ("2026-12-24 03:40", "2026-12-24 21:55"),
])
def test_upstox_session_ends_before_3_30_ist(ist, expected_utc):
    from app.domain import IST

    now = datetime.strptime(ist, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    assert next_upstox_expiry(now).astimezone(UTC).strftime("%Y-%m-%d %H:%M") == expected_utc


BASE = {"app_token": "a" * 32, "secret_key": "s" * 32, "hf_token": "hf_x"}


def test_settings_need_the_chosen_brokers_keys(monkeypatch):
    monkeypatch.chdir("/")  # keep a developer's .env out of it
    s = Settings(**BASE, broker="Upstox", upstox_api_key="k", upstox_api_secret="x", public_base_url="https://desk.example.com/")
    assert s.broker == "upstox" and s.broker_name == "Upstox" and s.upstox_callback == "https://desk.example.com/api/upstox/callback"
    assert Settings(**BASE, broker="upstox", upstox_api_key="k", upstox_api_secret="x", upstox_redirect_url="http://localhost:8000/cb").upstox_callback == \
        "http://localhost:8000/cb"
    with pytest.raises(ValueError, match="UPSTOX_API_KEY"):
        Settings(**BASE, broker="upstox")
    with pytest.raises(ValueError, match="KITE_API_KEY"):
        Settings(**BASE)
    with pytest.raises(ValueError, match="zerodha or upstox"):
        Settings(**BASE, broker="groww", kite_api_key="k", kite_api_secret="x")
    monkeypatch.setenv("KITE_ORDERS_IPV4", "false")
    assert Settings(**BASE, kite_api_key="k", kite_api_secret="x").orders_ipv4 is False
