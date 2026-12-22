"""Stand-in for Zerodha Kite Connect, for rehearsals only: instruments, history, quotes, orders, positions, the binary
price feed and order updates. It enforces the Zerodha rules the app depends on (market protection on market orders,
stop-loss trigger below the last price, a cap on modifications) and records any sale that would leave a short position."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import math
import os
import random
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from kitewire import frame, full_packet, index_packet

IST = ZoneInfo("Asia/Kolkata")
OFFSET = float(os.environ.get("FAKE_OFFSET_S", "0"))
API_KEY, API_SECRET = os.environ.get("FAKE_API_KEY", "fakekey"), os.environ.get("FAKE_API_SECRET", "fakesecret")
ACCESS = "fake-access-token"
HOLIDAYS = {date(2026, 12, 25), date(2027, 1, 26)}
app = FastAPI()


def now() -> datetime:
    return datetime.now(UTC) + timedelta(seconds=OFFSET)


def trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS


@dataclass
class Und:
    name: str
    token: int
    exchange: str
    symbol: str
    base: float
    vol: float
    step: float | None = None
    lot: int | None = None
    fno: str | None = None


UND = {
    "NIFTY": Und("NIFTY", 256265, "NSE", "NIFTY 50", 26000.0, 0.008, 50, 65, "NFO"),
    "BANKNIFTY": Und("BANKNIFTY", 260105, "NSE", "NIFTY BANK", 57000.0, 0.009, 100, 30, "NFO"),
    "SENSEX": Und("SENSEX", 265, "BSE", "SENSEX", 85000.0, 0.008, 100, 20, "BFO"),
    "VIX": Und("VIX", 264969, "NSE", "INDIA VIX", 13.0, 0.03),
}
BY_TOKEN = {u.token: u for u in UND.values()}


# ---------------- price history: deterministic per day ----------------

_days: dict[tuple[str, date], np.ndarray] = {}


def day_path(u: Und, d: date) -> np.ndarray:
    """390 one-minute closes from 09:15 (index uses 375, futures run to 15:40)."""
    k = (u.name, d)
    if k not in _days:
        prev = d - timedelta(days=1)
        while not trading_day(prev):
            prev -= timedelta(days=1)
        start = u.base if (d - date(2026, 9, 1)).days <= 0 else day_path(u, prev)[374]
        rng = np.random.default_rng(abs(hash((u.name, d.toordinal()))) % 2**32)
        gap = rng.normal(0, u.vol * 0.3)
        steps = rng.normal(0, u.vol / math.sqrt(375), 390)
        drift = rng.normal(0, u.vol * 0.4) / 375
        path = start * np.exp(gap + np.cumsum(steps + drift))
        if u.name == "VIX":
            path = np.clip(path, 9, 30)
        _days[k] = path
    return _days[k]


def minute_bars(u: Und, d: date, upto: datetime | None, fut: bool = False) -> list[list]:
    path = day_path(u, d)
    n = 385 if fut and d >= date(2026, 8, 3) else 375
    out = []
    rng = random.Random(hash((u.name, d.toordinal(), "bars")))
    prev = path[0] / (1 + rng.uniform(-1e-4, 1e-4))
    for i in range(n):
        ts = datetime.combine(d, time(9, 15), IST) + timedelta(minutes=i)
        if upto is not None and ts + timedelta(minutes=1) > upto:
            break
        c = float(path[i])
        o = float(prev)
        h, lo = max(o, c) * (1 + abs(rng.gauss(0, u.vol / 60))), min(o, c) * (1 - abs(rng.gauss(0, u.vol / 60)))
        vol = int(rng.uniform(4e4, 1.4e5) * (1.8 if i < 30 or i > 340 else 1.0)) if fut else 0
        out.append([ts, o, h, lo, c, vol])
        prev = c
    return out


# ---------------- live market ----------------


@dataclass
class Live:
    spot: dict[str, float] = field(default_factory=dict)
    day_open: dict[str, float] = field(default_factory=dict)
    day_high: dict[str, float] = field(default_factory=dict)
    day_low: dict[str, float] = field(default_factory=dict)
    prev_close: dict[str, float] = field(default_factory=dict)
    target: dict[str, tuple[float, float, float]] = field(default_factory=dict)  # name -> (from, to, end_time)
    volume: dict[int, int] = field(default_factory=dict)


LIVE = Live()


def init_live() -> None:
    t = now().astimezone(IST)
    d = t.date()
    prev = d - timedelta(days=1)
    while not trading_day(prev):
        prev -= timedelta(days=1)
    i = max(0, min(374, int((t - datetime.combine(d, time(9, 15), IST)).total_seconds() // 60)))
    for u in UND.values():
        path = day_path(u, d)
        LIVE.spot[u.name] = float(path[i])
        LIVE.day_open[u.name] = float(path[0])
        LIVE.day_high[u.name] = float(path[: i + 1].max())
        LIVE.day_low[u.name] = float(path[: i + 1].min())
        LIVE.prev_close[u.name] = float(day_path(u, prev)[374])


def step_live() -> None:
    tnow = asyncio.get_event_loop().time()
    for u in UND.values():
        s = LIVE.spot[u.name]
        tgt = LIVE.target.get(u.name)
        if tgt:
            _a, b, end = tgt
            s = b if tnow >= end else s + (b - s) * 0.25
            if tnow >= end:
                del LIVE.target[u.name]
        else:
            s *= math.exp(random.gauss(0, u.vol / math.sqrt(375 * 60)))
        LIVE.spot[u.name] = s
        LIVE.day_high[u.name] = max(LIVE.day_high[u.name], s)
        LIVE.day_low[u.name] = min(LIVE.day_low[u.name], s)


# ---------------- instruments ----------------


@dataclass
class Inst:
    token: int
    symbol: str
    name: str
    exchange: str
    kind: str  # FUT / CE / PE
    expiry: date
    strike: float
    lot: int


INST: dict[int, Inst] = {}
BY_SYMBOL: dict[str, Inst] = {}


def expiries(name: str) -> list[date]:
    def nxt(wd: int, n: int) -> list[date]:
        d, out = now().astimezone(IST).date(), []
        while len(out) < n:
            if d.weekday() == wd:
                e = d
                while not trading_day(e):
                    e -= timedelta(days=1)
                if e >= now().astimezone(IST).date():
                    out.append(e)
            d += timedelta(days=1)
        return out

    if name == "NIFTY":
        return nxt(1, 3)
    if name == "SENSEX":
        return nxt(3, 3)
    tues = nxt(1, 10)
    return [d for d in tues if (d + timedelta(days=7)).month != d.month][:2]


def build_instruments() -> None:
    n = 1
    for u in (UND["NIFTY"], UND["BANKNIFTY"], UND["SENSEX"]):
        seg = 2 if u.fno == "NFO" else 5
        for e in expiries(u.name):
            centre = round(LIVE.spot[u.name] / u.step) * u.step
            width = int(0.10 * centre / u.step)
            for k in range(-width, width + 1):
                strike = centre + k * u.step
                for side in ("CE", "PE"):
                    tok = (n << 8) | seg
                    n += 1
                    sym = f"{u.name}{e:%y%m%d}{int(strike)}{side}"
                    INST[tok] = BY_SYMBOL[f"{u.fno}:{sym}"] = Inst(tok, sym, u.name, u.fno, side, e, strike, u.lot)
        months = sorted({e for e in expiries(u.name) if (e + timedelta(days=7)).month != e.month} or {expiries(u.name)[-1]})
        for e in months:
            tok = (n << 8) | seg
            n += 1
            sym = f"{u.name}{e:%y%b}FUT".upper()
            INST[tok] = BY_SYMBOL[f"{u.fno}:{sym}"] = Inst(tok, sym, u.name, u.fno, "FUT", e, 0.0, u.lot)


def black76(f: float, k: float, t: float, iv: float, side: str) -> float:
    s = iv * math.sqrt(t)
    d1 = math.log(f / k) / s + s / 2
    d2 = d1 - s
    n = lambda x: 0.5 * math.erfc(-x / math.sqrt(2))
    return f * n(d1) - k * n(d2) if side == "CE" else k * n(-d2) - f * n(-d1)


def quote_of(i: Inst) -> dict:
    u = UND[i.name]
    s = LIVE.spot[i.name]
    t_exp = datetime.combine(i.expiry, time(15, 30), IST)
    t = max((t_exp - now()).total_seconds(), 600) / (365 * 86400)
    f = s * (1 + 0.065 * t)
    if i.kind == "FUT":
        mid = f
        oi = 12_000_000 if i.name == "NIFTY" else 3_000_000
    else:
        m = math.log(i.strike / f)
        iv = 0.12 + 0.6 * m * m - (0.08 * m if i.kind == "PE" else 0.04 * m)
        mid = max(black76(f, i.strike, t, iv, i.kind), 0.05)
        oi = int(8e6 * math.exp(-((i.strike / s - 1) / 0.02) ** 2) + 2e5) // u.lot * u.lot
    half = max(0.05, round(mid * 0.0015 / 0.05) * 0.05)
    bid, ask = max(0.05, round((mid - half) / 0.05) * 0.05), round((mid + half) / 0.05) * 0.05
    v = LIVE.volume.setdefault(i.token, random.randint(2_000_000, 9_000_000) // u.lot * u.lot)
    LIVE.volume[i.token] = v + random.randint(0, 20) * u.lot
    prev = mid * 0.97
    return {"ltp": round(mid / 0.05) * 0.05, "bid": bid, "ask": ask, "oi": oi, "volume": LIVE.volume[i.token], "prev": prev, "lot": u.lot}


# ---------------- auth helpers ----------------


def authed(req: Request) -> bool:
    return req.headers.get("authorization") == f"token {API_KEY}:{ACCESS}"


def err(status: int, kind: str, msg: str) -> JSONResponse:
    return JSONResponse({"status": "error", "error_type": kind, "message": msg}, status)


def ok(data) -> JSONResponse:
    return JSONResponse({"status": "success", "data": data})


@app.post("/session/token")
async def session(req: Request):
    f = await req.form()
    want = hashlib.sha256(f"{API_KEY}{f.get('request_token')}{API_SECRET}".encode()).hexdigest()
    if f.get("checksum") != want:
        return err(403, "TokenException", "Invalid checksum")
    return ok({"access_token": ACCESS, "user_id": "FA1234", "login_time": f"{now().astimezone(IST):%Y-%m-%d %H:%M:%S}"})


@app.get("/instruments/{exchange}")
async def instruments(exchange: str, req: Request):
    if not authed(req):
        return err(403, "TokenException", "Invalid access token")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["instrument_token", "exchange_token", "tradingsymbol", "name", "last_price", "expiry", "strike", "tick_size", "lot_size",
                "instrument_type", "segment", "exchange"])
    if exchange in ("NSE", "BSE"):
        for u in UND.values():
            if u.exchange == exchange:
                w.writerow([u.token, u.token >> 8, u.symbol, u.symbol, 0, "", 0, 0, 0, "EQ", "INDICES", exchange])
        w.writerow([738561, 2885, "RELIANCE", "RELIANCE INDUSTRIES", 0, "", 0, 0.05, 1, "EQ", exchange, exchange])
    elif exchange in ("NFO", "BFO"):
        for i in INST.values():
            if i.exchange == exchange:
                w.writerow([i.token, i.token >> 8, i.symbol, i.name, 0, i.expiry.isoformat(), i.strike, 0.05, i.lot, i.kind,
                            f"{exchange}-{'FUT' if i.kind == 'FUT' else 'OPT'}", exchange])
    return PlainTextResponse(buf.getvalue(), media_type="text/csv")


@app.get("/instruments/historical/{token}/{interval}")
async def historical(token: int, interval: str, req: Request):
    if not authed(req):
        return err(403, "TokenException", "Invalid access token")
    q = req.query_params
    frm = datetime.strptime(q["from"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    to = min(datetime.strptime(q["to"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST), now())
    rows = []
    if token in BY_TOKEN:
        u, fut = BY_TOKEN[token], False
    elif token in INST and INST[token].kind == "FUT":
        u, fut = UND[INST[token].name], True
    elif token in INST:
        i = INST[token]
        if interval == "day":
            d = frm.date()
            if trading_day(d) and d < now().astimezone(IST).date():
                qq = quote_of(i)
                rows.append([f"{datetime.combine(d, time(0), IST):%Y-%m-%dT%H:%M:%S%z}", qq["prev"], qq["prev"] * 1.1, qq["prev"] * 0.9,
                             qq["prev"], 100000, int(qq["oi"] * 0.95)])
        return ok({"candles": rows})
    else:
        return err(400, "InputException", "invalid token")
    d = frm.date()
    while d <= to.date():
        if trading_day(d):
            bars = minute_bars(u, d, to if d == now().astimezone(IST).date() else None, fut)
            if interval == "day":
                if bars and d < now().astimezone(IST).date():
                    rows.append([f"{datetime.combine(d, time(0), IST):%Y-%m-%dT%H:%M:%S%z}", bars[0][1], max(b[2] for b in bars),
                                 min(b[3] for b in bars), bars[-1][4], sum(b[5] for b in bars), 0])
            else:
                step = {"minute": 1, "5minute": 5, "15minute": 15}[interval]
                for j in range(0, len(bars), step):
                    g = bars[j : j + step]
                    if g[0][0] < frm or g[0][0] >= to:
                        continue
                    rows.append([f"{g[0][0]:%Y-%m-%dT%H:%M:%S%z}", g[0][1], max(b[2] for b in g), min(b[3] for b in g), g[-1][4],
                                 sum(b[5] for b in g), 0])
        d += timedelta(days=1)
    return ok({"candles": rows})


@app.get("/quote")
async def quote(req: Request):
    if not authed(req):
        return err(403, "TokenException", "Invalid access token")
    out = {}
    stamp = f"{now().astimezone(IST):%Y-%m-%d %H:%M:%S}"
    for key in req.query_params.getlist("i"):
        ex, sym = key.split(":", 1)
        u = next((x for x in UND.values() if x.exchange == ex and x.symbol == sym), None)
        if u:
            s = LIVE.spot[u.name]
            out[key] = {"instrument_token": u.token, "last_price": round(s, 2), "timestamp": stamp,
                        "ohlc": {"open": LIVE.day_open[u.name], "high": LIVE.day_high[u.name], "low": LIVE.day_low[u.name], "close": LIVE.prev_close[u.name]}}
            continue
        i = BY_SYMBOL.get(key)
        if i is None:
            continue
        qq = quote_of(i)
        lot = qq["lot"]
        out[key] = {"instrument_token": i.token, "last_price": qq["ltp"], "volume": qq["volume"], "oi": qq["oi"], "timestamp": stamp,
                    "ohlc": {"open": qq["prev"], "high": qq["ltp"] * 1.05, "low": qq["prev"] * 0.9, "close": round(qq["prev"], 2)},
                    "depth": {"buy": [{"price": round(qq["bid"] - 0.05 * j, 2), "quantity": lot * (5 + j), "orders": 2 + j} for j in range(5)],
                              "sell": [{"price": round(qq["ask"] + 0.05 * j, 2), "quantity": lot * (4 + j), "orders": 1 + j} for j in range(5)]}}
    return ok(out)


@app.get("/user/margins/equity")
async def margins(req: Request):
    return ok({"net": 500000.0}) if authed(req) else err(403, "TokenException", "Invalid access token")


# ---------------- orders ----------------


@dataclass
class Ord:
    id: str
    tag: str
    exchange: str
    symbol: str
    side: str
    qty: int
    order_type: str
    price: float | None
    trigger: float | None
    status: str
    filled: int = 0
    avg: float = 0.0
    mods: int = 0
    message: str = ""


ORDERS: dict[str, Ord] = {}
NET: dict[str, int] = {}
STATE = {"violations": [], "rejections": [], "market_orders": 0, "fills": 0}
CLIENTS: set[WebSocket] = set()
_seq = 250101000000000


def odict(o: Ord) -> dict:
    return {"order_id": o.id, "tag": o.tag, "exchange": o.exchange, "tradingsymbol": o.symbol, "transaction_type": o.side, "quantity": o.qty,
            "filled_quantity": o.filled, "average_price": round(o.avg, 2), "order_type": o.order_type, "price": o.price or 0,
            "trigger_price": o.trigger or 0, "status": o.status, "status_message": o.message, "product": "MIS"}


async def notify(o: Ord) -> None:
    import json

    msg = json.dumps({"type": "order", "data": odict(o)})
    for ws in list(CLIENTS):
        try:
            await ws.send_text(msg)
        except Exception:
            CLIENTS.discard(ws)


async def match(o: Ord) -> None:
    if o.status not in ("OPEN", "TRIGGER PENDING"):
        return
    i = BY_SYMBOL[f"{o.exchange}:{o.symbol}"]
    q = quote_of(i)
    if o.status == "TRIGGER PENDING":
        if q["ltp"] > (o.trigger or 0):
            return
        o.status = "OPEN"
        await notify(o)
    px = q["ask"] if o.side == "BUY" else q["bid"]
    if o.order_type in ("LIMIT", "SL") and (px > o.price if o.side == "BUY" else px < o.price):
        return
    key = f"{o.exchange}:{o.symbol}"
    if o.side == "SELL" and NET.get(key, 0) - o.qty < 0:
        STATE["violations"].append(f"sell of {o.qty} {o.symbol} with only {NET.get(key, 0)} held (order {o.id}, tag {o.tag})")
        o.status, o.message = "REJECTED", "Insufficient funds for selling options"
        await notify(o)
        return
    NET[key] = NET.get(key, 0) + (o.qty if o.side == "BUY" else -o.qty)
    o.filled, o.avg, o.status = o.qty, px, "COMPLETE"
    STATE["fills"] += 1
    await notify(o)


def need(form, *keys):
    missing = [k for k in keys if not form.get(k)]
    if missing:
        raise ValueError(f"missing {', '.join(missing)}")


@app.post("/orders/regular")
async def place(req: Request):
    global _seq
    if not authed(req):
        return err(403, "TokenException", "Invalid access token")
    f = await req.form()
    try:
        need(f, "exchange", "tradingsymbol", "transaction_type", "quantity", "product", "order_type")
    except ValueError as e:
        return err(400, "InputException", str(e))
    key = f"{f['exchange']}:{f['tradingsymbol']}"
    if key not in BY_SYMBOL:
        return err(400, "InputException", "Invalid `tradingsymbol`.")
    ot = f["order_type"]
    if ot in ("MARKET", "SL-M") and f.get("market_protection") in (None, "", "0"):
        STATE["rejections"].append("market order without market protection")
        return err(400, "InputException", "Market orders without market protection are not allowed via API. Please set market protection or use a Limit order.")
    qty = int(f["quantity"])
    lot = BY_SYMBOL[key].lot
    if qty % lot:
        return err(400, "InputException", f"Quantity should be a multiple of lot size {lot}")
    price = float(f["price"]) if f.get("price") else None
    trig = float(f["trigger_price"]) if f.get("trigger_price") else None
    q = quote_of(BY_SYMBOL[key])
    if ot == "SL":
        if trig is None or price is None:
            return err(400, "InputException", "Trigger price and price are required for SL orders")
        if f["transaction_type"] == "SELL" and (trig >= q["ltp"] or price > trig):
            STATE["rejections"].append(f"SL sell trigger {trig} not below ltp {q['ltp']}")
            return err(400, "InputException", "Trigger price for stoploss sell orders should be lower than the last traded price.")
    if ot == "MARKET":
        STATE["market_orders"] += 1
    _seq += 1
    o = Ord(str(_seq), f.get("tag", ""), f["exchange"], f["tradingsymbol"], f["transaction_type"], qty, ot, price, trig,
            "TRIGGER PENDING" if ot == "SL" else "OPEN")
    ORDERS[o.id] = o
    await match(o)
    return ok({"order_id": o.id})


@app.put("/orders/regular/{oid}")
async def modify(oid: str, req: Request):
    if not authed(req):
        return err(403, "TokenException", "Invalid access token")
    o = ORDERS.get(oid)
    if o is None:
        return err(400, "InputException", "Invalid order id")
    if o.status not in ("OPEN", "TRIGGER PENDING"):
        return err(400, "OrderException", f"Order cannot be modified as it is being processed or is {o.status.lower()}")
    if o.mods >= 25:
        return err(400, "OrderException", "Maximum allowed order modifications exceeded")
    f = await req.form()
    ot = f.get("order_type", o.order_type)
    if ot in ("MARKET", "SL-M") and f.get("market_protection") in (None, "", "0"):
        STATE["rejections"].append("modify to market without protection")
        return err(400, "InputException", "Market orders without market protection are not allowed via API.")
    qty = int(f.get("quantity", o.qty))
    if qty < o.filled:
        return err(400, "InputException", "Quantity cannot be less than filled quantity")
    trig = float(f["trigger_price"]) if f.get("trigger_price") else (o.trigger if ot == "SL" else None)
    q = quote_of(BY_SYMBOL[f"{o.exchange}:{o.symbol}"])
    if ot == "SL" and o.side == "SELL" and o.status == "TRIGGER PENDING" and trig is not None and trig >= q["ltp"]:
        STATE["rejections"].append(f"modify SL trigger {trig} not below ltp {q['ltp']}")
        return err(400, "InputException", "Trigger price for stoploss sell orders should be lower than the last traded price.")
    if ot != "SL" and o.status == "TRIGGER PENDING":
        o.status = "OPEN"
    if ot == "MARKET":
        STATE["market_orders"] += 1
    o.order_type, o.qty, o.trigger, o.mods = ot, qty, trig, o.mods + 1
    o.price = float(f["price"]) if f.get("price") else (None if ot == "MARKET" else o.price)
    await match(o)
    return ok({"order_id": o.id})


@app.delete("/orders/regular/{oid}")
async def cancel(oid: str, req: Request):
    o = ORDERS.get(oid)
    if not authed(req) or o is None:
        return err(400, "InputException", "Invalid order id")
    if o.status not in ("OPEN", "TRIGGER PENDING"):
        return err(400, "OrderException", f"Order is {o.status.lower()}")
    o.status = "CANCELLED"
    await notify(o)
    return ok({"order_id": o.id})


@app.get("/orders")
async def orders(req: Request):
    return ok([odict(o) for o in ORDERS.values()]) if authed(req) else err(403, "TokenException", "Invalid access token")


@app.get("/orders/{oid}")
async def order(oid: str, req: Request):
    o = ORDERS.get(oid)
    if not authed(req) or o is None:
        return err(400, "InputException", "Invalid order id")
    return ok([odict(o)])


@app.get("/portfolio/positions")
async def positions(req: Request):
    if not authed(req):
        return err(403, "TokenException", "Invalid access token")
    net = [{"exchange": k.split(":")[0], "tradingsymbol": k.split(":")[1], "product": "MIS", "quantity": v} for k, v in NET.items()]
    return ok({"net": net, "day": net})


# ---------------- feed ----------------


@app.websocket("/ws")
async def feed(ws: WebSocket):
    if ws.query_params.get("api_key") != API_KEY or ws.query_params.get("access_token") != ACCESS:
        await ws.close(code=1008)
        return
    await ws.accept()
    CLIENTS.add(ws)
    subs: set[int] = set()

    async def reader():
        import json

        while True:
            m = json.loads(await ws.receive_text())
            if m.get("a") == "subscribe":
                subs.update(int(x) for x in m["v"])

    task = asyncio.create_task(reader())
    try:
        while not task.done():
            await asyncio.sleep(1.0)
            ts = int(now().timestamp())
            pk = []
            for tok in list(subs):
                if tok in BY_TOKEN:
                    u = BY_TOKEN[tok]
                    pk.append(index_packet(tok, LIVE.spot[u.name], LIVE.day_high[u.name], LIVE.day_low[u.name], LIVE.day_open[u.name],
                                           LIVE.prev_close[u.name], ts))
                elif tok in INST:
                    i = INST[tok]
                    q = quote_of(i)
                    lot = q["lot"]
                    pk.append(full_packet(tok, q["ltp"], ltq=lot, atp=q["ltp"], volume=q["volume"], buy_qty=lot * 50, sell_qty=lot * 45,
                                          open_=q["prev"], high=q["ltp"] * 1.05, low=q["prev"] * 0.9, close=q["prev"], ltt=ts - 1, oi=q["oi"],
                                          oi_high=q["oi"], oi_low=q["oi"], ts=ts,
                                          bids=[(lot * 5, q["bid"], 2)], asks=[(lot * 4, q["ask"], 1)]))
            for j in range(0, len(pk), 400):
                await ws.send_bytes(frame(pk[j : j + 400]))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        task.cancel()
        CLIENTS.discard(ws)


async def market_loop():
    while True:
        await asyncio.sleep(1.0)
        step_live()
        for o in list(ORDERS.values()):
            await match(o)


@app.on_event("startup")
async def startup():
    init_live()
    build_instruments()
    asyncio.create_task(market_loop())


# ---------------- rehearsal controls and a news feed ----------------


@app.post("/control/move")
async def move(req: Request):
    d = await req.json()
    name = d["name"]
    LIVE.target[name] = (LIVE.spot[name], float(d["to"]), asyncio.get_event_loop().time() + float(d.get("seconds", 5)))
    return {"from": LIVE.spot[name], "to": d["to"]}


@app.get("/control/state")
async def state():
    return {"spot": LIVE.spot, "net": NET, "orders": [odict(o) | {"mods": o.mods} for o in ORDERS.values()], **STATE}


@app.get("/rss")
async def rss():
    t = now().astimezone(IST)
    items = [("RBI keeps repo rate unchanged at 6%, signals pause in tightening", 6), ("FIIs buy Rs 3,200 crore of Indian shares as Sensex rises", 3)]
    body = "".join(f"<item><title>{h}</title><link>http://127.0.0.1:9001/story/{n}</link><description>{h}.</description>"
                   f"<pubDate>{(t - timedelta(minutes=m)):%a, %d %b %Y %H:%M:%S} +0530</pubDate></item>" for n, (h, m) in enumerate(items))
    return Response(f'<?xml version="1.0"?><rss version="2.0"><channel><title>Fake wire</title>{body}</channel></rss>', media_type="application/rss+xml")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("FAKE_KITE_PORT", "9001")), log_level="warning")
