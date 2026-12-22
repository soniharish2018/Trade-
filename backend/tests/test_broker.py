from datetime import UTC, datetime

import httpx
import pytest

from app.domain import Tick
from app.trading.broker import (
    KiteBroker,
    NewOrder,
    OrderRejected,
    OrderUnknown,
    PaperBroker,
    tick_down,
    tick_up,
)
from app.trading.limits import DayRecord, TradingConfig, blocked, size

T = datetime(2026, 12, 23, 5, 0, tzinfo=UTC)


async def token():
    return "acc"


def kite(handler):
    b = KiteBroker("key", token, "http://kite")
    b.http = httpx.AsyncClient(base_url="http://kite", transport=httpx.MockTransport(handler))
    return b


async def test_place_sends_what_zerodha_requires():
    got = {}

    def h(req):
        got.clear()
        got.update(dict(httpx.QueryParams(req.content.decode())))
        got["auth"] = req.headers["authorization"]
        return httpx.Response(200, json={"status": "success", "data": {"order_id": "250101000012345"}})

    b = kite(h)
    oid = await b.place(NewOrder("NFO", "NIFTY26D2926000CE", "k", "SELL", 130, "MARKET", "id1S2x3"))
    assert oid == "250101000012345"
    assert got["market_protection"] == "-1" and got["product"] == "MIS" and got["tag"] == "id1S2x3" and got["auth"] == "token key:acc"
    await b.place(NewOrder("NFO", "X", "k", "SELL", 65, "SL", "t2", price=90.25, trigger=95.0))
    assert got["trigger_price"] == "95.00" and got["price"] == "90.25" and "market_protection" not in got


@pytest.mark.parametrize("status,body,exc", [
    (400, {"status": "error", "error_type": "InputException", "message": "Invalid tradingsymbol"}, OrderRejected),
    (403, {"status": "error", "error_type": "TokenException", "message": "Incorrect api_key or access_token"}, OrderRejected),
    (400, {"status": "error", "error_type": "OrderException", "message": "Order request not allowed from this IP"}, OrderRejected),
    (502, {"status": "error", "error_type": "NetworkException", "message": "Gateway timed out"}, OrderUnknown),
    (500, {"status": "error", "error_type": "GeneralException", "message": "?"}, OrderUnknown),
])
async def test_errors_are_classified(status, body, exc):
    b = kite(lambda req: httpx.Response(status, json=body))
    with pytest.raises(exc) as e:
        await b.place(NewOrder("NFO", "X", "k", "BUY", 65, "LIMIT", "t", price=1.0))
    if "IP" in body["message"]:
        assert e.value.kind == "ip"
    if body["error_type"] == "TokenException":
        assert e.value.kind == "auth"


async def test_timeout_is_unknown_but_refused_connection_is_rejected():
    def slow(req):
        raise httpx.ReadTimeout("slow", request=req)

    def down(req):
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(OrderUnknown):
        await kite(slow).place(NewOrder("NFO", "X", "k", "BUY", 65, "LIMIT", "t", price=1.0))
    with pytest.raises(OrderRejected):
        await kite(down).place(NewOrder("NFO", "X", "k", "BUY", 65, "LIMIT", "t", price=1.0))


async def test_find_by_tag_and_position():
    book = [{"order_id": "1", "tag": "abc", "status": "COMPLETE", "quantity": 65, "filled_quantity": 65, "average_price": 101.5,
             "order_type": "LIMIT", "transaction_type": "BUY", "tradingsymbol": "X", "exchange": "NFO"}]

    def h(req):
        if req.url.path == "/orders":
            return httpx.Response(200, json={"status": "success", "data": book})
        return httpx.Response(200, json={"status": "success", "data": {"net": [
            {"exchange": "NFO", "tradingsymbol": "X", "product": "MIS", "quantity": 65}, {"exchange": "NFO", "tradingsymbol": "Y", "product": "MIS", "quantity": 5}]}})

    b = kite(h)
    st = await b.find("abc")
    assert st.status == "COMPLETE" and st.filled == 65 and st.avg_price == 101.5
    assert await b.find("nope") is None
    assert await b.net_qty("NFO", "X") == 65


async def test_paper_fills_only_at_real_prices():
    q = {"k": Tick("k", T, 100.0, "t", bid=99.5, ask=100.5)}
    p = PaperBroker(q.get)
    a = await p.place(NewOrder("NFO", "X", "k", "BUY", 65, "LIMIT", "a", price=100.0))
    assert (await p.order(a)).status == "OPEN"  # limit below the offer
    q["k"] = Tick("k", T, 99.8, "t", bid=99.6, ask=99.9)
    p.on_tick(q["k"])
    st = await p.order(a)
    assert st.status == "COMPLETE" and st.avg_price == 99.9
    s = await p.place(NewOrder("NFO", "X", "k", "SELL", 65, "SL", "s", price=94.0, trigger=95.0))
    assert (await p.order(s)).status == "TRIGGER_PENDING"
    q["k"] = Tick("k", T, 94.9, "t", bid=93.0, ask=95.5)  # through the trigger, bid below the limit
    p.on_tick(q["k"])
    assert (await p.order(s)).status == "OPEN"
    await p.modify(s, order_type="MARKET", qty=65)
    st = await p.order(s)
    assert st.status == "COMPLETE" and st.avg_price == 93.0


def test_ticks():
    assert tick_down(100.07) == 100.05 and tick_up(100.01) == 100.05 and tick_up(100.05) == 100.05 and tick_down(0.04) == 0.0


def test_limits():
    with pytest.raises(ValueError):
        TradingConfig.from_dict({"mode": "AUTO"})  # live needs loss limits
    cfg = TradingConfig.from_dict({"mode": "AUTO", "risk_per_trade": 2000, "max_daily_loss": 5000, "max_lots": 5})
    assert size(cfg, DayRecord(), 900, 6000, 1e6) == (2, None)
    assert size(cfg, DayRecord(realised=-4500), 900, 6000, 1e6)[0] == 0  # only ₹500 of today's limit left
    assert size(cfg, DayRecord(), 900, 6000, 7000)[0] == 1  # funds
    assert size(cfg, DayRecord(), 2500, 6000, 1e6)[1].startswith("One lot risks")
    assert blocked(cfg, DayRecord(active=1), "NIFTY") == "Another trade is already open"
    assert blocked(cfg, DayRecord(realised=-5000), "NIFTY").startswith("Daily loss limit")
    assert blocked(cfg, DayRecord(losses_in_a_row=2), "NIFTY") is not None
    assert blocked(cfg, DayRecord(), "NIFTY") is None

