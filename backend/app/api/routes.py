"""HTTP and WebSocket API for the Android app. Every route except the broker's login callbacks needs the app token."""

from __future__ import annotations

import asyncio
import hmac
import logging
from datetime import date, datetime, time, timedelta
from typing import Any

import orjson
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

from ..alerts.push import KINDS
from ..analysis.bars import resample, to_rows
from ..analysis.snapshot import detail
from ..brain.shadow import scoreboard
from ..bus import dumps
from ..clock import ist_day
from ..db import audit, put_setting
from ..domain import INDICES, IST, IndexCode, idx_key, utcnow
from ..engine import Engine
from ..ingest.markets import global_row
from ..news.engine import news_item
from ..providers.base import ProviderError
from ..trading.limits import TradingConfig

log = logging.getLogger(__name__)
router = APIRouter()


class JSON(Response):
    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        return dumps(content)


def engine(request: Request) -> Engine:
    return request.app.state.engine


def authorised(request: Request) -> None:
    token = request.app.state.settings.app_token.get_secret_value()
    got = request.headers.get("authorization", "")
    if not hmac.compare_digest(got.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Wrong or missing app token")


auth = [Depends(authorised)]


def code_of(code: str) -> IndexCode:
    try:
        return IndexCode(code.upper())
    except ValueError as e:
        raise HTTPException(404, "Unknown index") from e


# ---------------------------------------------------------------- dashboard


@router.get("/api/dashboard", dependencies=auth, response_class=JSON)
async def dashboard(e: Engine = Depends(engine)) -> Any:
    now = utcnow()
    trades = [e.desk.view(t) for t in e.desk.trades.values() if t.origin == "desk"]
    mode = "LIVE" if e.desk.cfg.live else "PAPER"
    day = await e.desk.day(mode)
    calls = [c for c in e.last_call.values() if c and c["action"] != "NO_TRADE" and c["at"] > now - timedelta(hours=2)]
    best = max(calls, key=lambda c: c["confidence"], default=None)
    unread = await e.pool.fetchval("SELECT count(*) FROM alerts WHERE ts > now() - interval '1 day'")
    return {
        "server_time": now, "phase": e.phase(), "next_open": e.hub.clock.next_open(now) if not e.hub.clock.is_fno_live(now) else None,
        "mode": e.desk.cfg.mode, "kite": e.session.status() | {"login_needed": not e.session.connected},
        "feed": e.bus.get("feed") or {"provider": None, "flowing": False},
        "sentiment": e.sentiment(), "indices": [e.card(c) for c in INDICES],
        "global": e.bus.get("global") or [], "news": (e.bus.get("news") or [])[:6],
        "events": [x for x in e.hub.events if x["starts_at"] >= now - timedelta(minutes=30)][:6],
        "best_setup": best, "trades": trades, "cycle": e.cycle_note,
        "today": {"mode": mode, "trades": day.opened, "realised": round(day.realised, 2), "unrealised": round(day.unrealised, 2)},
        "budget": {"spent_usd": round(await e.spent_today(), 4), "limit_usd": e.hf.budget}, "alerts_today": unread,
    }


@router.get("/api/index/{code}", dependencies=auth, response_class=JSON)
async def index_detail(code: str, e: Engine = Depends(engine)) -> Any:
    c = code_of(code)
    snap = e.snaps.get(c)
    today = ist_day(utcnow())
    m5 = e.store.five(c, today)
    since = int(datetime.combine(e.hub.clock.previous_trading_day(today), time(9, 0), IST).timestamp())
    m5 = m5.slice(int((m5.ts < since).sum()), len(m5))
    rows = await e.pool.fetch(
        """SELECT id, ts, role, model, action, confidence, valid, outcome, payload, packet_id FROM decisions
           WHERE index_code=$1 ORDER BY ts DESC LIMIT 30""", c.value)
    view = e.hub.views.get(c)
    return {
        "card": e.card(c), "detail": detail(snap) if snap else None, "decisions": [decision_row(r) for r in rows],
        "candles": {"m5": to_rows(m5), "m15": to_rows(resample(m5, 15)), "d1": to_rows(e.store.daily(idx_key(c), today).tail(60))},
        "chain": None if view is None else {k: getattr(view, k) for k in ("atm", "atm_iv", "pcr_oi", "pcr_volume", "max_pain", "call_wall", "put_wall",
                                                                          "expected_move", "skew", "score", "reasons", "notes")},
        "news": (e.hub.news.get(c).detail if e.hub.news.get(c) else {}),
    }


def decision_row(r: Any) -> dict[str, Any]:
    p = r["payload"] or {}
    plan = p.get("plan") or {}
    return {
        "id": r["id"], "ts": r["ts"], "role": r["role"], "model": r["model"], "action": r["action"], "confidence": r["confidence"],
        "valid": r["valid"], "outcome": r["outcome"], "packet_id": r["packet_id"], "thesis": plan.get("thesis") or p.get("error", ""),
        "plan": plan or None, "premiums": p.get("premiums"), "checks": p.get("checks", []), "latency_ms": p.get("latency_ms"),
        "cost_usd": p.get("cost_usd"), "provider": p.get("provider"),
    }


@router.get("/api/decisions", dependencies=auth, response_class=JSON)
async def decisions(index: str | None = None, limit: int = Query(50, le=200), e: Engine = Depends(engine)) -> Any:
    if index:
        rows = await e.pool.fetch("SELECT * FROM decisions WHERE index_code=$1 ORDER BY ts DESC LIMIT $2", code_of(index).value, limit)
    else:
        rows = await e.pool.fetch("SELECT * FROM decisions ORDER BY ts DESC LIMIT $1", limit)
    return [decision_row(r) | {"index": r["index_code"]} for r in rows]


@router.get("/api/packets/{pid}", dependencies=auth, response_class=JSON)
async def packet(pid: int, e: Engine = Depends(engine)) -> Any:
    r = await e.pool.fetchrow("SELECT id, ts, index_code, payload FROM packets WHERE id=$1", pid)
    if r is None:
        raise HTTPException(404, "Not found")
    return {"id": r["id"], "ts": r["ts"], "index": r["index_code"], "facts": r["payload"]["facts"]}


@router.get("/api/chain/{code}", dependencies=auth, response_class=JSON)
async def chain(code: str, expiry: date | None = None, e: Engine = Depends(engine)) -> Any:
    c = code_of(code)
    data = e.bus.get(f"chain:{c}:{expiry}") if expiry else e.bus.get(f"chain:{c}")
    if data is None:
        raise HTTPException(404, "Option chain not loaded yet")
    return data


@router.get("/api/news", dependencies=auth, response_class=JSON)
async def news(index: str | None = None, hours: int = Query(24, le=72), e: Engine = Depends(engine)) -> Any:
    rows = await e.news.recent(hours=hours, index=code_of(index).value if index else None, limit=100)
    return [news_item(r) for r in rows]


@router.get("/api/global", dependencies=auth, response_class=JSON)
async def global_markets(e: Engine = Depends(engine)) -> Any:
    now = utcnow()
    comps = {c: next((x for x in s.components if x.name == "global"), None) for c, s in e.snaps.items()}
    flows = [{"day": f.day, "participant": f.participant, "segment": f.segment, "net_cr": round(f.net_cr, 1)} for f in e.hub.flows[-30:]]
    g = comps.get(IndexCode.NIFTY)
    return {"quotes": [global_row(q, now) for q in e.hub.globals_], "score": g.score if g else None, "reason": g.reason if g else "",
            "items": g.detail.get("items", []) if g else [], "flows": flows, "phase": e.phase()}


# ---------------------------------------------------------------- trades


def trade_row(r: Any) -> dict[str, Any]:
    d = dict(r)
    plan = d.pop("plan", {}) or {}
    d["thesis"] = plan.get("thesis", "")
    d["index"] = d.pop("index_code")
    d["qty"] = d["lots"] * d["lot_size"]
    return d


@router.get("/api/trades", dependencies=auth, response_class=JSON)
async def trades(origin: str = "desk", limit: int = Query(50, le=300), e: Engine = Depends(engine)) -> Any:
    rows = await e.pool.fetch("SELECT * FROM trades WHERE origin=$1 ORDER BY created_at DESC LIMIT $2", origin, limit)
    live = {t.id: e.desk.view(t) for t in e.desk.trades.values()}
    return [live.get(r["id"]) or trade_row(r) for r in rows]


@router.get("/api/trades/{tid}", dependencies=auth, response_class=JSON)
async def trade(tid: int, e: Engine = Depends(engine)) -> Any:
    r = await e.pool.fetchrow("SELECT * FROM trades WHERE id=$1", tid)
    if r is None:
        raise HTTPException(404, "Not found")
    t = e.desk.trades.get(tid)
    out = e.desk.view(t) if t else trade_row(r)
    out["events"] = [dict(x) for x in await e.pool.fetch("SELECT ts, kind, detail FROM trade_events WHERE trade_id=$1 ORDER BY ts", tid)]
    out["orders"] = [dict(x) for x in await e.pool.fetch(
        "SELECT purpose, side, order_type, qty, price, trigger_price, status, filled_qty, avg_price, broker_id, message, created_at FROM orders WHERE trade_id=$1 ORDER BY id", tid)]
    out["plan"] = (r["plan"] or {}).get("plan")
    out["premiums"] = (r["plan"] or {}).get("premiums")
    return out


@router.post("/api/trades/{tid}/approve", dependencies=auth, response_class=JSON)
async def approve(tid: int, e: Engine = Depends(engine)) -> Any:
    why = await e.desk.approve(tid)
    if why:
        raise HTTPException(409, why)
    await audit(e.pool, "app", "approve", {"trade": tid})
    return {"ok": True}


@router.post("/api/trades/{tid}/reject", dependencies=auth, response_class=JSON)
async def reject(tid: int, e: Engine = Depends(engine)) -> Any:
    why = await e.desk.reject(tid)
    if why:
        raise HTTPException(409, why)
    return {"ok": True}


@router.post("/api/trades/{tid}/exit", dependencies=auth, response_class=JSON)
async def exit_trade(tid: int, e: Engine = Depends(engine)) -> Any:
    why = await e.desk.request_exit(tid, "MANUAL")
    if why:
        raise HTTPException(409, why)
    await audit(e.pool, "app", "exit", {"trade": tid})
    return {"ok": True}


@router.post("/api/kill", dependencies=auth, response_class=JSON)
async def kill(e: Engine = Depends(engine)) -> Any:
    n = await e.desk.kill()
    await put_setting(e.pool, "trading", e.desk.cfg.as_dict())
    await audit(e.pool, "app", "kill", {"closed": n})
    return {"ok": True, "closing": n}


# ---------------------------------------------------------------- settings


class SettingsIn(BaseModel):
    trading: dict[str, Any] | None = None
    models: dict[str, Any] | None = None
    budget_usd: float | None = Field(None, ge=0.2, le=100)
    alerts: dict[str, bool] | None = None
    confirm_live: bool = False


async def settings_view(e: Engine) -> dict[str, Any]:
    return {"trading": e.desk.cfg.as_dict(), "models": e.models, "budget_usd": e.hf.budget,
            "alerts": {k: {"on": e.alerts.enabled.get(k, True), "label": v} for k, v in KINDS.items()},
            "kite": e.session.status(), "strategy": {k: getattr(e.hub.params, k) for k in ("entry_from", "entry_to", "square_off", "min_risk_reward")}}


@router.get("/api/settings", dependencies=auth, response_class=JSON)
async def get_settings(e: Engine = Depends(engine)) -> Any:
    return await settings_view(e)


@router.put("/api/settings", dependencies=auth, response_class=JSON)
async def put_settings(body: SettingsIn, e: Engine = Depends(engine)) -> Any:
    if body.trading is not None:
        try:
            cfg = TradingConfig.from_dict(e.desk.cfg.as_dict() | body.trading)
        except (ValueError, TypeError) as err:
            raise HTTPException(422, str(err)) from err
        if cfg.live and not e.desk.cfg.live:
            if not body.confirm_live:
                raise HTTPException(428, "Confirm that real orders will be placed with real money")
            if not e.session.connected:
                raise HTTPException(409, f"Log in to {e.broker_name} first")
        e.desk.cfg = cfg
        await put_setting(e.pool, "trading", cfg.as_dict())
        await audit(e.pool, "app", "settings.trading", cfg.as_dict())
    if body.models is not None:
        known = set(e.hf.catalog) if e.hf.catalog else None
        for k in ("scout", "decider", "manage", "news"):
            v = body.models.get(k)
            if v is None:
                continue
            if v and known is not None and v.partition(":")[0] not in known:
                raise HTTPException(422, f"{v} is not served by Hugging Face Inference Providers right now")
            if not v and k != "manage":
                raise HTTPException(422, f"Pick a {k} model")
            e.models[k] = v
        if "shadows" in body.models:
            sh = [str(x) for x in body.models["shadows"]][:4]
            e.models["shadows"] = sh
        await put_setting(e.pool, "models", e.models)
    if body.budget_usd is not None:
        e.hf.budget = body.budget_usd
        await put_setting(e.pool, "budget_usd", body.budget_usd)
    if body.alerts is not None:
        e.alerts.enabled.update({k: v for k, v in body.alerts.items() if k in KINDS})
        await put_setting(e.pool, "alerts", e.alerts.enabled)
    return await settings_view(e)


@router.get("/api/models", dependencies=auth, response_class=JSON)
async def models(e: Engine = Depends(engine)) -> Any:
    try:
        if not e.hf.catalog:
            await e.hf.refresh()
    except Exception as err:
        return {"catalog": [], "error": str(err), "scoreboard": await scoreboard(e.pool)}
    cat = []
    for mid, hosts in sorted(e.hf.catalog.items()):
        if not hosts:
            continue
        best = e.hf.hosts(mid, 1200)[0]
        cat.append({"id": mid, "hosts": len(hosts), "schema": any(h.schema for h in hosts), "price_in": best.price_in, "price_out": best.price_out,
                    "first_token_ms": best.first_token_ms, "tokens_per_s": best.tokens_per_s, "context": best.context})
    return {"catalog": cat, "selected": e.models, "scoreboard": await scoreboard(e.pool)}


@router.get("/api/scoreboard", dependencies=auth, response_class=JSON)
async def board(days: int = Query(30, le=365), e: Engine = Depends(engine)) -> Any:
    return await scoreboard(e.pool, days)


@router.get("/api/performance", dependencies=auth, response_class=JSON)
async def performance(days: int = Query(30, le=365), e: Engine = Depends(engine)) -> Any:
    rows = await e.pool.fetch(
        """SELECT index_code, mode, date_trunc('hour', entered_at AT TIME ZONE 'Asia/Kolkata') AS hour, net_pnl, exit_reason, entered_at
           FROM trades WHERE origin='desk' AND state='CLOSED' AND created_at > now() - make_interval(days => $1) ORDER BY entered_at""", days)
    by: dict[str, dict[str, dict[str, float]]] = {"index": {}, "hour": {}, "exit": {}}
    equity, peak, dd = 0.0, 0.0, 0.0
    curve = []
    for r in rows:
        pnl = r["net_pnl"] or 0.0
        for k, v in (("index", r["index_code"]), ("hour", f"{r['hour']:%H}:00" if r["hour"] else "?"), ("exit", r["exit_reason"] or "?")):
            b = by[k].setdefault(v, {"trades": 0, "wins": 0, "net": 0.0})
            b["trades"] += 1
            b["wins"] += pnl > 0
            b["net"] = round(b["net"] + pnl, 2)
        equity += pnl
        peak = max(peak, equity)
        dd = min(dd, equity - peak)
        curve.append({"t": r["entered_at"], "equity": round(equity, 2)})
    wins = [r["net_pnl"] for r in rows if (r["net_pnl"] or 0) > 0]
    losses = [r["net_pnl"] for r in rows if (r["net_pnl"] or 0) <= 0]
    return {"trades": len(rows), "net": round(equity, 2), "win_rate": round(len(wins) / len(rows) * 100, 1) if rows else None,
            "avg_win": round(sum(wins) / len(wins), 2) if wins else None, "avg_loss": round(sum(losses) / len(losses), 2) if losses else None,
            "profit_factor": round(sum(wins) / -sum(losses), 2) if wins and losses and sum(losses) < 0 else None, "max_drawdown": round(dd, 2),
            "by_index": by["index"], "by_hour": by["hour"], "by_exit": by["exit"], "equity": curve}


# ---------------------------------------------------------------- alerts and devices


@router.get("/api/alerts", dependencies=auth, response_class=JSON)
async def alerts(limit: int = Query(100, le=300), e: Engine = Depends(engine)) -> Any:
    rows = await e.pool.fetch("SELECT id, ts, kind, index_code AS index, title, body, data FROM alerts ORDER BY ts DESC LIMIT $1", limit)
    return [dict(r) for r in rows]


class DeviceIn(BaseModel):
    token: str = Field(min_length=20, max_length=4096)


@router.post("/api/devices", dependencies=auth, response_class=JSON)
async def device(body: DeviceIn, e: Engine = Depends(engine)) -> Any:
    await e.pool.execute(
        "INSERT INTO devices (token) VALUES ($1) ON CONFLICT (token) DO UPDATE SET last_seen=now()", body.token)
    return {"ok": True, "push": e.alerts.fcm is not None}


# ---------------------------------------------------------------- health


@router.get("/api/health", dependencies=auth, response_class=JSON)
async def health(e: Engine = Depends(engine)) -> Any:
    return {"phase": e.phase(), "kite": e.session.status(), "feed": e.bus.get("feed"), "providers": e.bus.health_all(),
            "tasks": {n: ("running" if not t.done() else "stopped") for n, t in e.tasks.items()}, "data_started": e.data_started,
            "models": e.models, "budget": {"spent_usd": round(await e.spent_today(), 4), "limit_usd": e.hf.budget},
            "listeners": e.bus.listeners, "server_time": utcnow()}


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"ok": "yes"}


# ---------------------------------------------------------------- broker login (Zerodha or Upstox)
# The app knows only /api/kite/*; those routes serve whichever broker BROKER names.


@router.get("/api/kite/login", dependencies=auth, response_class=JSON)
@router.get("/api/broker/login", dependencies=auth, response_class=JSON)
async def broker_login(e: Engine = Depends(engine)) -> Any:
    return {"url": e.login.login_url(e.session.new_state()), "broker": e.broker_name}


PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><title>{broker}</title>
<body style="font-family:system-ui;margin:3em 1.5em;max-width:30em"><h2>{title}</h2><p>{body}</p></body>"""


def page(e: Engine, title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(PAGE.format(broker=e.broker_name, title=title, body=body), status)


async def _finish_login(e: Engine, which: str, state: str | None, code: str | None, ok: bool) -> HTMLResponse:
    if e.broker_provider != which:
        return page(e, "Wrong login page", f"This server uses {e.broker_name}. Start the login again from the app.", 400)
    if not ok or not code:
        return page(e, "Login cancelled", "Go back to the app and try again.", 400)
    if not state or not e.session.check_state(state):
        return page(e, "Login link expired", "Start the login again from the app.", 400)
    try:
        got = await e.login.exchange(code)
    except ProviderError as err:
        return page(e, f"{e.broker_name} refused the login", str(err)[:200], 502)
    token, user = got if isinstance(got, tuple) else (got, None)
    await e.session.save(token, user)
    await audit(e.pool, "app", f"{which}.login", {})
    return page(e, f"{e.broker_name} connected", "You can close this page and go back to the app.")


@router.get("/api/kite/callback", response_class=HTMLResponse)
async def kite_callback(request_token: str | None = None, status: str | None = None, state: str | None = None,
                        e: Engine = Depends(engine)) -> HTMLResponse:
    return await _finish_login(e, "kite", state, request_token, status == "success")


@router.get("/api/upstox/callback", response_class=HTMLResponse)
async def upstox_callback(code: str | None = None, state: str | None = None, error: str | None = None,
                          e: Engine = Depends(engine)) -> HTMLResponse:
    return await _finish_login(e, "upstox", state, code, not error)


@router.get("/api/kite/status", dependencies=auth, response_class=JSON)
@router.get("/api/broker/status", dependencies=auth, response_class=JSON)
async def broker_status(e: Engine = Depends(engine)) -> Any:
    return e.session.status()


@router.post("/api/kite/logout", dependencies=auth, response_class=JSON)
@router.post("/api/broker/logout", dependencies=auth, response_class=JSON)
async def broker_logout(e: Engine = Depends(engine)) -> Any:
    if any(t.mode == "LIVE" and t.state in ("ENTERING", "OPEN", "EXITING") for t in e.desk.trades.values()):
        raise HTTPException(409, "A live trade is open; close it before disconnecting")
    await e.session.clear()
    return {"ok": True}


# ---------------------------------------------------------------- live socket


@router.websocket("/api/live")
async def live(ws: WebSocket) -> None:
    app = ws.app
    token = app.state.settings.app_token.get_secret_value()
    got = ws.headers.get("authorization", "")
    if not hmac.compare_digest(got.encode(), f"Bearer {token}".encode()):
        await ws.close(code=4401)
        return
    await ws.accept()
    e: Engine = app.state.engine
    chain_for: set[str] = set()

    async def reader() -> None:
        while True:
            msg = orjson.loads(await ws.receive_text())
            if "chain" in msg:
                chain_for.clear()
                if msg["chain"]:
                    chain_for.add(str(msg["chain"]).upper())

    task = asyncio.create_task(reader())
    try:
        await ws.send_bytes(dumps({"type": "hello", "data": {"server_time": utcnow(), "mode": e.desk.cfg.mode}}))
        async for kind, raw in e.bus.listen():
            if kind.startswith("chain:") and kind.split(":")[1] not in chain_for:
                continue
            await ws.send_text(raw.decode())
            if task.done():
                break
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        task.cancel()
