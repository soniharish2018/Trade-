"""Stand-in for Upstox, for rehearsals only: login, the public instrument files, history, option chain, the protobuf
price feed, orders, positions and funds. It shares the simulated market and the order matching of fakekite.py, and
enforces the Upstox rules the app depends on (market protection on market orders, stop-loss trigger below the last
price, the instrument key on every order) and records any sale that would leave a short position."""

from __future__ import annotations

import asyncio
import gzip
import json
import math
import os
import sys
from datetime import UTC, datetime, time, timedelta
from urllib.parse import urlencode

import orjson
import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, RedirectResponse, Response

import fakekite as K

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
from app.providers import upstox_feed_pb2 as pb  # noqa: E402

API_KEY, API_SECRET = os.environ.get("FAKE_API_KEY", "fakekey"), os.environ.get("FAKE_API_SECRET", "fakesecret")
ACCESS = "fake-upstox-day-token"
PORT = int(os.environ.get("FAKE_UPSTOX_PORT", "9003"))
INDEX_KEY = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank", "SENSEX": "BSE_INDEX|SENSEX", "VIX": "NSE_INDEX|India VIX"}
BY_INDEX_KEY = {v: k for k, v in INDEX_KEY.items()}
app = FastAPI()
SEQ = [260101000000000]


def ukey(i: K.Inst) -> str:
    return f"{'NSE_FO' if i.exchange == 'NFO' else 'BSE_FO'}|{i.token >> 8}"


def usym(i: K.Inst) -> str:
    """Upstox's style: NIFTY 26000 CE 29 DEC 26, or NIFTY FUT 29 DEC 26."""
    when = f"{i.expiry:%d %b %y}".upper()
    return f"{i.name} FUT {when}" if i.kind == "FUT" else f"{i.name} {int(i.strike)} {i.kind} {when}"


BY_UKEY: dict[str, K.Inst] = {}


def ok(data) -> JSONResponse:
    return JSONResponse({"status": "success", "data": data})


def err(status: int, message: str, code: str = "UDAPI1000") -> JSONResponse:
    return JSONResponse({"status": "error", "errors": [{"errorCode": code, "message": message, "propertyPath": None, "invalidValue": None}]}, status)


def authed(req: Request) -> bool:
    return req.headers.get("authorization") == f"Bearer {ACCESS}"


def ms(d: datetime) -> int:
    return int(d.timestamp() * 1000)


def iv_of(i: K.Inst) -> float:
    s = K.LIVE.spot[i.name]
    t = max((datetime.combine(i.expiry, time(15, 30), K.IST) - K.now()).total_seconds(), 600) / (365 * 86400)
    m = math.log(i.strike / (s * (1 + 0.065 * t)))
    return 0.12 + 0.6 * m * m - (0.08 * m if i.kind == "PE" else 0.04 * m)


# ---------------- login ----------------


@app.get("/v2/login/authorization/dialog")
async def dialog(req: Request):
    q = req.query_params
    if q.get("client_id") != API_KEY or q.get("response_type") != "code":
        return err(400, "Invalid Credentials", "UDAPI100016")
    return RedirectResponse(f"{q['redirect_uri']}?{urlencode({'code': 'fakecode', 'state': q.get('state', '')})}", 302)


@app.post("/v2/login/authorization/token")
async def token(req: Request):
    f = await req.form()
    if f.get("client_id") != API_KEY or f.get("client_secret") != API_SECRET or f.get("grant_type") != "authorization_code":
        return err(401, "Invalid Credentials", "UDAPI100016")
    if f.get("code") in (None, "", "bad") or not str(f.get("redirect_uri", "")).endswith("/api/upstox/callback"):
        return err(400, "Invalid Auth code", "UDAPI100057")
    return JSONResponse({"email": "rehearsal@example.com", "exchanges": ["NSE", "NFO", "BSE", "BFO"], "products": ["D", "I"], "broker": "UPSTOX",
                         "user_id": "FU1234", "user_name": "Rehearsal", "order_types": ["MARKET", "LIMIT", "SL", "SL-M"], "user_type": "individual",
                         "poa": False, "is_active": True, "access_token": ACCESS, "extended_token": None})


# ---------------- instrument files (public, gzip) ----------------


@app.get("/assets/{name}.json.gz")
async def assets(name: str):
    rows = []
    if name in ("NSE", "BSE"):
        fno = "NFO" if name == "NSE" else "BFO"
        for i in K.INST.values():
            if i.exchange != fno:
                continue
            rows.append({"instrument_key": ukey(i), "exchange_token": str(i.token >> 8), "trading_symbol": usym(i), "name": i.name,
                         "expiry": ms(datetime.combine(i.expiry, time(15, 30), K.IST)), "strike_price": i.strike, "lot_size": i.lot,
                         "tick_size": 5.0, "instrument_type": i.kind, "underlying_key": INDEX_KEY[i.name], "segment": f"{name}_FO", "exchange": name})
        rows.append({"instrument_key": f"{name}_EQ|INE002A01018", "trading_symbol": "RELIANCE", "instrument_type": "EQ", "segment": f"{name}_EQ"})
    return Response(gzip.compress(orjson.dumps(rows)), media_type="application/gzip")


# ---------------- history ----------------


def _rows(u: K.Und, fut: bool, unit: str, step: int, d0, d1, upto: datetime) -> list[list]:
    rows = []
    d = d0
    while d <= d1:
        if K.trading_day(d):
            bars = K.minute_bars(u, d, upto if d == K.now().astimezone(K.IST).date() else None, fut)
            if unit == "days":
                if bars and d < K.now().astimezone(K.IST).date():
                    rows.append([datetime.combine(d, time(0), K.IST).isoformat(), bars[0][1], max(b[2] for b in bars), min(b[3] for b in bars),
                                 bars[-1][4], sum(b[5] for b in bars), 0])
            else:
                for j in range(0, len(bars), step):
                    g = bars[j : j + step]
                    rows.append([g[0][0].isoformat(), g[0][1], max(b[2] for b in g), min(b[3] for b in g), g[-1][4], sum(b[5] for b in g), 0])
        d += timedelta(days=1)
    return rows[::-1]  # Upstox sends newest first


def _history(key: str, unit: str, step: int, d0, d1):
    upto = K.now()
    if key in BY_INDEX_KEY:
        return ok({"candles": _rows(K.UND[BY_INDEX_KEY[key]], False, unit, step, d0, d1, upto)})
    i = BY_UKEY.get(key)
    if i is None:
        return err(400, "Invalid Instrument key", "UDAPI1021")
    if i.kind == "FUT":
        return ok({"candles": _rows(K.UND[i.name], True, unit, step, d0, d1, upto)})
    rows = []
    if unit == "days":
        q = K.quote_of(i)
        d = d0
        while d <= d1:
            if K.trading_day(d) and d < K.now().astimezone(K.IST).date():
                rows.append([datetime.combine(d, time(0), K.IST).isoformat(), q["prev"], q["prev"] * 1.1, q["prev"] * 0.9, q["prev"], 100000, int(q["oi"] * 0.95)])
            d += timedelta(days=1)
    return ok({"candles": rows[::-1]})


@app.get("/v3/historical-candle/intraday/{key}/{unit}/{step}")
async def intraday(key: str, unit: str, step: int, req: Request):
    if not authed(req):
        return err(401, "Invalid token used to access API", "UDAPI100050")
    today = K.now().astimezone(K.IST).date()
    return _history(key, unit, step, today, today)


@app.get("/v3/historical-candle/{key}/{unit}/{step}/{to}/{frm}")
async def historical(key: str, unit: str, step: int, to: str, frm: str, req: Request):
    if not authed(req):
        return err(401, "Invalid token used to access API", "UDAPI100050")
    d0, d1 = datetime.fromisoformat(frm).date(), datetime.fromisoformat(to).date()
    d1 = min(d1, K.now().astimezone(K.IST).date() - timedelta(days=1))  # history ends yesterday; today is "intraday"
    return _history(key, unit, step, d0, d1)


# ---------------- option chain ----------------


@app.get("/v2/option/chain")
async def chain(req: Request):
    if not authed(req):
        return err(401, "Invalid token used to access API", "UDAPI100050")
    name = BY_INDEX_KEY.get(req.query_params.get("instrument_key", ""))
    exp = req.query_params.get("expiry_date")
    if name is None or not exp:
        return err(400, "Invalid Instrument key", "UDAPI1021")
    legs: dict[float, dict] = {}
    for i in K.INST.values():
        if i.name != name or i.kind == "FUT" or i.expiry.isoformat() != exp:
            continue
        q = K.quote_of(i)
        legs.setdefault(i.strike, {})["call_options" if i.kind == "CE" else "put_options"] = {
            "instrument_key": ukey(i),
            "market_data": {"ltp": q["ltp"], "bid_price": q["bid"], "ask_price": q["ask"], "bid_qty": q["lot"] * 5, "ask_qty": q["lot"] * 4,
                            "volume": q["volume"], "oi": q["oi"], "prev_oi": int(q["oi"] * 0.95), "close_price": round(q["prev"], 2)},
            "option_greeks": {"iv": round(iv_of(i) * 100, 2), "delta": 0, "gamma": 0, "theta": 0, "vega": 0, "pop": 0},
        }
    spot = K.LIVE.spot[name]
    return ok([{"expiry": exp, "pcr": 1.0, "strike_price": k, "underlying_key": INDEX_KEY[name], "underlying_spot_price": round(spot, 2)} | v
               for k, v in sorted(legs.items())])


# ---------------- the protobuf price feed ----------------


@app.get("/v3/feed/market-data-feed/authorize")
async def authorize(req: Request):
    if not authed(req):
        return err(401, "Invalid token used to access API", "UDAPI100050")
    return ok({"authorized_redirect_uri": f"ws://127.0.0.1:{PORT}/feed?code=fakefeed"})


def _feed(key: str, mode: str, ts: int) -> pb.Feed | None:
    f = pb.Feed()
    if key in BY_INDEX_KEY:
        n = BY_INDEX_KEY[key]
        x = f.fullFeed.indexFF
        x.ltpc.ltp, x.ltpc.ltt, x.ltpc.cp = round(K.LIVE.spot[n], 2), ts, K.LIVE.prev_close[n]
        o = x.marketOHLC.ohlc.add()
        o.interval, o.open, o.high, o.low, o.close = "1d", K.LIVE.day_open[n], K.LIVE.day_high[n], K.LIVE.day_low[n], K.LIVE.spot[n]
        return f
    i = BY_UKEY.get(key)
    if i is None:
        return None
    q = K.quote_of(i)
    if mode == "option_greeks" and i.kind != "FUT":
        g = f.firstLevelWithGreeks
        g.ltpc.ltp, g.ltpc.ltt, g.ltpc.cp = q["ltp"], ts, q["prev"]
        g.firstDepth.bidQ, g.firstDepth.bidP, g.firstDepth.askQ, g.firstDepth.askP = q["lot"] * 5, q["bid"], q["lot"] * 4, q["ask"]
        g.vtt, g.oi, g.iv = q["volume"], q["oi"], iv_of(i)
        return f
    m = f.fullFeed.marketFF
    m.ltpc.ltp, m.ltpc.ltt, m.ltpc.cp = q["ltp"], ts, q["prev"]
    b = m.marketLevel.bidAskQuote.add()
    b.bidQ, b.bidP, b.askQ, b.askP = q["lot"] * 5, q["bid"], q["lot"] * 4, q["ask"]
    o = m.marketOHLC.ohlc.add()
    o.interval, o.open, o.high, o.low, o.close = "1d", q["prev"], q["ltp"] * 1.05, q["prev"] * 0.9, q["ltp"]
    m.atp, m.vtt, m.oi = q["ltp"], q["volume"], q["oi"]
    return f


@app.websocket("/feed")
async def feed(ws: WebSocket):
    if ws.query_params.get("code") != "fakefeed":
        await ws.close(code=1008)
        return
    await ws.accept()
    subs: dict[str, str] = {}

    async def reader():
        while True:
            m = await ws.receive()
            raw = m.get("bytes") or (m.get("text") or "").encode()
            if not raw:
                if m.get("type") == "websocket.disconnect":
                    return
                continue
            d = json.loads(raw)
            if d.get("method") == "sub":
                for k in d["data"]["instrumentKeys"]:
                    subs[k] = d["data"]["mode"]

    task = asyncio.create_task(reader())
    try:
        while not task.done():
            await asyncio.sleep(1.0)
            ts = int(K.now().timestamp() * 1000)
            r = pb.FeedResponse()
            r.type, r.currentTs = pb.live_feed, ts
            for k, mode in list(subs.items()):
                f = _feed(k, mode, ts)
                if f is not None:
                    r.feeds[k].CopyFrom(f)
            if r.feeds:
                await ws.send_bytes(r.SerializeToString())
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        task.cancel()


# ---------------- orders ----------------

STATUS = {"OPEN": "open", "TRIGGER PENDING": "trigger pending", "COMPLETE": "complete", "CANCELLED": "cancelled", "REJECTED": "rejected"}
UKEY_OF: dict[str, str] = {}  # order id -> instrument key


def uorder(o: K.Ord) -> dict:
    i = K.BY_SYMBOL[f"{o.exchange}:{o.symbol}"]
    return {"order_id": o.id, "tag": o.tag or None, "exchange": o.exchange, "instrument_token": ukey(i), "trading_symbol": usym(i), "tradingsymbol": usym(i),
            "transaction_type": o.side, "quantity": o.qty, "filled_quantity": o.filled, "pending_quantity": o.qty - o.filled,
            "average_price": round(o.avg, 2), "order_type": o.order_type, "price": o.price or 0.0, "trigger_price": o.trigger or 0.0,
            "status": STATUS.get(o.status, o.status.lower()), "status_message": o.message or None, "product": "I", "validity": "DAY"}


async def _body(req: Request) -> dict:
    try:
        return orjson.loads(await req.body())
    except orjson.JSONDecodeError:
        return {}


@app.post("/v3/order/place")
async def place(req: Request):
    if not authed(req):
        return err(401, "Invalid token used to access API", "UDAPI100050")
    b = await _body(req)
    for k in ("quantity", "product", "validity", "price", "instrument_token", "order_type", "transaction_type", "disclosed_quantity", "trigger_price"):
        if k not in b:
            return err(400, f"{k} is required", "UDAPI1004")
    i = BY_UKEY.get(b["instrument_token"])
    if i is None:
        return err(400, "Invalid instrument_token", "UDAPI1021")
    if b["product"] != "I":
        K.STATE["rejections"].append(f"product {b['product']} instead of intraday")
    ot = b["order_type"]
    if ot in ("MARKET", "SL-M") and b.get("market_protection", -1) == 0:
        K.STATE["rejections"].append("market order without market protection")
        return err(400, "Market orders without market protection are not allowed via API", "UDAPI1123")
    qty = int(b["quantity"])
    if qty % i.lot:
        return err(400, f"Quantity should be in multiples of lot size {i.lot}", "UDAPI1029")
    price = float(b["price"]) or None
    trig = float(b["trigger_price"]) or None
    q = K.quote_of(i)
    if ot == "SL":
        if trig is None or price is None:
            return err(400, "Trigger price and price are required for SL orders", "UDAPI1004")
        if b["transaction_type"] == "SELL" and (trig >= q["ltp"] or price > trig):
            K.STATE["rejections"].append(f"SL sell trigger {trig} not below ltp {q['ltp']}")
            return err(400, "Trigger price should be less than last traded price for stop loss sell orders", "UDAPI1048")
    if ot == "MARKET":
        K.STATE["market_orders"] += 1
    SEQ[0] += 1
    o = K.Ord(str(SEQ[0]), b.get("tag") or "", i.exchange, i.symbol, b["transaction_type"], qty, ot, price if ot != "MARKET" else None, trig,
              "TRIGGER PENDING" if ot == "SL" else "OPEN")
    K.ORDERS[o.id] = o
    await K.match(o)
    return JSONResponse({"status": "success", "data": {"order_ids": [o.id]}, "metadata": {"latency": 12}})


@app.put("/v3/order/modify")
async def modify(req: Request):
    if not authed(req):
        return err(401, "Invalid token used to access API", "UDAPI100050")
    b = await _body(req)
    o = K.ORDERS.get(str(b.get("order_id")))
    if o is None:
        return err(400, "Order not found", "UDAPI100010")
    if o.status not in ("OPEN", "TRIGGER PENDING"):
        return err(400, f"Order cannot be modified as it is {STATUS.get(o.status, o.status).lower()}", "UDAPI100040")
    for k in ("quantity", "validity", "price", "order_type", "trigger_price"):
        if k not in b:
            return err(400, f"{k} is required", "UDAPI1004")
    ot = b["order_type"]
    if ot in ("MARKET", "SL-M") and b.get("market_protection", -1) == 0:
        K.STATE["rejections"].append("modify to market without protection")
        return err(400, "Market orders without market protection are not allowed via API", "UDAPI1123")
    qty = int(b["quantity"])
    if qty < o.filled:
        return err(400, "Quantity cannot be less than filled quantity", "UDAPI1004")
    trig = float(b["trigger_price"]) or None
    q = K.quote_of(K.BY_SYMBOL[f"{o.exchange}:{o.symbol}"])
    if ot == "SL" and o.side == "SELL" and o.status == "TRIGGER PENDING" and trig is not None and trig >= q["ltp"]:
        K.STATE["rejections"].append(f"modify SL trigger {trig} not below ltp {q['ltp']}")
        return err(400, "Trigger price should be less than last traded price for stop loss sell orders", "UDAPI1048")
    if ot != "SL" and o.status == "TRIGGER PENDING":
        o.status = "OPEN"
    if ot == "MARKET":
        K.STATE["market_orders"] += 1
    o.order_type, o.qty, o.trigger, o.mods = ot, qty, trig if ot == "SL" else None, o.mods + 1
    o.price = None if ot == "MARKET" else (float(b["price"]) or o.price)
    await K.match(o)
    return JSONResponse({"status": "success", "data": {"order_id": o.id}, "metadata": {"latency": 9}})


@app.delete("/v3/order/cancel")
async def cancel(req: Request):
    o = K.ORDERS.get(req.query_params.get("order_id", ""))
    if not authed(req):
        return err(401, "Invalid token used to access API", "UDAPI100050")
    if o is None:
        return err(400, "Order not found", "UDAPI100010")
    if o.status not in ("OPEN", "TRIGGER PENDING"):
        return err(400, f"Order is {STATUS.get(o.status, o.status)}", "UDAPI100040")
    o.status = "CANCELLED"
    return JSONResponse({"status": "success", "data": {"order_id": o.id}, "metadata": {"latency": 7}})


@app.get("/v2/order/details")
async def details(req: Request):
    if not authed(req):
        return err(401, "Invalid token used to access API", "UDAPI100050")
    o = K.ORDERS.get(req.query_params.get("order_id", ""))
    return ok(uorder(o)) if o else err(400, "Order not found", "UDAPI100010")


@app.get("/v2/order/retrieve-all")
async def book(req: Request):
    return ok([uorder(o) for o in K.ORDERS.values()]) if authed(req) else err(401, "Invalid token used to access API", "UDAPI100050")


@app.get("/v2/portfolio/short-term-positions")
async def positions(req: Request):
    if not authed(req):
        return err(401, "Invalid token used to access API", "UDAPI100050")
    out = []
    for k, v in K.NET.items():
        i = K.BY_SYMBOL[k]
        out.append({"exchange": i.exchange, "instrument_token": ukey(i), "trading_symbol": usym(i), "tradingsymbol": usym(i), "product": "I", "quantity": v})
    return ok(out)


@app.get("/v2/user/get-funds-and-margin")
async def funds(req: Request):
    if not authed(req):
        return err(401, "Invalid token used to access API", "UDAPI100050")
    return ok({"equity": {"used_margin": 0.0, "payin_amount": 0.0, "span_margin": 0.0, "adhoc_margin": 0.0, "notional_cash": 0.0,
                          "available_margin": 500000.0, "exposure_margin": 0.0}})


# ---------------- extras the app asks for (empty here) ----------------


@app.get("/v2/market/holidays")
async def holidays(req: Request):
    return ok([])


@app.get("/v2/market/{who}")
async def flows(who: str, req: Request):
    return ok({})


@app.get("/v2/instruments/search")
async def search(req: Request):
    return ok([])


@app.get("/v2/news")
async def news(req: Request):
    return ok([])


# ---------------- rehearsal controls and the news wire, shared with fakekite ----------------


@app.post("/control/move")
async def move(req: Request):
    return await K.move(req)


@app.get("/control/state")
async def state():
    return await K.state()


@app.get("/rss")
async def rss():
    return await K.rss()


@app.on_event("startup")
async def startup():
    K.init_live()
    K.build_instruments()
    BY_UKEY.update({ukey(i): i for i in K.INST.values()})
    asyncio.create_task(K.market_loop())


if __name__ == "__main__":
    print(f"fake upstox on {PORT}, {datetime.now(UTC):%H:%M:%S}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
