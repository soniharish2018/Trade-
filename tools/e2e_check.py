"""Rehearsal: the real backend against a stand-in broker (Zerodha or Upstox, from BROKER) and a stand-in Hugging Face.
Exits non-zero on any failure."""

import asyncio
import json
import os
import sys
import time
from collections import Counter
from urllib.parse import parse_qs, urlparse

import httpx
import websockets

BROKER = os.environ.get("BROKER", "zerodha")
NAME = "Upstox" if BROKER == "upstox" else "Zerodha"
B, K = "http://127.0.0.1:8000", os.environ.get("FAKE_URL", "http://127.0.0.1:9003" if BROKER == "upstox" else "http://127.0.0.1:9001")
H = {"Authorization": f"Bearer {os.environ['APP_TOKEN']}"}
results: list[tuple[str, bool, str]] = []


def log(*a):
    print(f"[{time.strftime('%H:%M:%S')}]", *a, flush=True)


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    log(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))
    return ok


async def until(fn, timeout, every=2.0, what=""):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            last = await fn()
            if last:
                return last
        except Exception as e:
            last = e
        await asyncio.sleep(every)
    raise TimeoutError(f"timed out waiting for {what}: {last}")


async def main():
    msgs = Counter()
    async with httpx.AsyncClient(timeout=30) as c:
        await until(lambda: c.get(B + "/healthz"), 90, what="backend")
        # News: only the stand-in wire (the sandbox cannot reach real publishers).
        import subprocess

        subprocess.run(["su", "postgres", "-c", "psql -q indexdesk_e2e -c \"UPDATE news_sources SET enabled=false; INSERT INTO news_sources "
                        f"(id, name, url, reliability, naive_tz) VALUES ('wire', 'Stand-in wire', '{K}/rss', 0.8, 'Asia/Kolkata')\""], check=True)
        check("app token required", (await c.get(B + "/api/dashboard")).status_code == 401)
        d = (await c.get(B + "/api/dashboard", headers=H)).json()
        check(f"asks for a {NAME} login", d["kite"]["login_needed"] and d["kite"].get("broker") == NAME)

        url = (await c.get(B + "/api/kite/login", headers=H)).json()["url"]
        q = parse_qs(urlparse(url).query)
        if BROKER == "upstox":
            check("login url carries api key and redirect", q["client_id"] == ["fakekey"] and q["redirect_uri"] == [B + "/api/upstox/callback"], url)
            r = await c.get(B + "/api/upstox/callback", params={"code": "c1", "state": "1.2.3"})
            check("forged login state refused", r.status_code == 400)
            hop = await c.get(url)  # Upstox's login page sends the browser back to our callback with a code
            r = await c.get(hop.headers["location"])
        else:
            state = parse_qs(q["redirect_params"][0])["state"][0]
            check("login url carries api key", q["api_key"] == ["fakekey"])
            r = await c.get(B + "/api/kite/callback", params={"request_token": "rt1", "status": "success", "state": "1.2.3"})
            check("forged login state refused", r.status_code == 400)
            r = await c.get(B + "/api/kite/callback", params={"request_token": "rt1", "status": "success", "state": state})
        check("login completes", r.status_code == 200 and "connected" in r.text, r.text[:80])

        async def started():
            h = (await c.get(B + "/api/health", headers=H)).json()
            return h if h["data_started"] else None

        h = await until(started, 120, what="market data")
        check("contracts and history loaded", h["data_started"])

        body = {"trading": {"mode": "AUTO", "risk_per_trade": 20000, "max_daily_loss": 50000, "max_lots": 2, "min_confidence": 65}}
        r = await c.put(B + "/api/settings", headers=H, json=body)
        check("live mode needs explicit confirmation", r.status_code == 428)
        r = await c.put(B + "/api/settings", headers=H, json=body | {"confirm_live": True})
        check("live AUTO mode accepted", r.status_code == 200 and r.json()["trading"]["mode"] == "AUTO", r.text[:120])

        async def ws_listen():
            async with websockets.connect("ws://127.0.0.1:8000/api/live", additional_headers=H) as ws:
                await ws.send(json.dumps({"chain": "NIFTY"}))
                async for m in ws:
                    msgs[json.loads(m)["type"].split(":")[0]] += 1

        wst = asyncio.create_task(ws_listen())

        async def cards_live():
            d = (await c.get(B + "/api/dashboard", headers=H)).json()
            n = next(x for x in d["indices"] if x["code"] == "NIFTY")
            return d if n.get("status") == "LIVE" and n.get("score") is not None else None

        d = await until(cards_live, 120, what="live NIFTY card")
        n = next(x for x in d["indices"] if x["code"] == "NIFTY")
        check("NIFTY card is live", True, f"{n['ltp']} {n['outlook']} score {n['score']} S {n['support']} R {n['resistance']} VWAP {n['vwap']}")

        async def chain_ready():
            r = await c.get(B + "/api/chain/NIFTY", headers=H)
            return r.json() if r.status_code == 200 and len(r.json()["rows"]) > 10 else None

        ch = await until(chain_ready, 120, what="option chain")
        s = ch["summary"]
        check("option chain analysed", s["pcr_oi"] is not None and s["max_pain"] is not None,
              f"ATM {s['atm']} IV {s['atm_iv']:.1f} PCR {s['pcr_oi']:.2f} max pain {s['max_pain']} walls {s['put_wall']}/{s['call_wall']} OI change known: {s['pcr_oi_change'] is not None}")

        log("waiting for the next five-minute decision cycle…")

        async def a_trade():
            ts = (await c.get(B + "/api/trades", headers=H)).json()
            return ts[0] if ts else None

        t = await until(a_trade, 420, every=3, what="a trade from the models")
        check("models agreed and a live trade was created", t["mode"] == "LIVE", f"{t['symbol']} {t['lots']} lots, limit {t['entry_limit']}, "
              f"stop {t['stop_loss']}, T1 {t['target1']}, T2 {t['target2']}, R:R {t['risk_reward']}")
        decs = (await c.get(B + "/api/decisions?index=NIFTY&limit=5", headers=H)).json()
        roles = {x["role"]: x for x in decs}
        check("scout and decider both logged", {"scout", "decider"} <= set(roles), ", ".join(f"{x['role']}:{x['action']} {x['outcome'][:50]}" for x in decs))

        async def opened():
            x = (await c.get(B + f"/api/trades/{t['id']}", headers=H)).json()
            return x if x["state"] == "OPEN" and any(o["purpose"] == "STOP" and o["status"] in ("TRIGGER_PENDING", "PENDING", "SENT") for o in x["orders"]) else None

        x = await until(opened, 60, what="fill and stop-loss")
        stop = next(o for o in x["orders"] if o["purpose"] == "STOP")
        check(f"entry filled at {NAME}", x["filled_qty"] == t["qty"], f"{x['filled_qty']} @ {x['entry_price']}")
        check(f"stop-loss resting at {NAME} for every unit", stop["qty"] == x["filled_qty"] and stop["order_type"] == "SL",
              f"SL {stop['qty']} trigger {stop['trigger_price']} limit {stop['price']}")

        up = x["index_target1"] + 0.25 * (x["index_target1"] - x["index_entry"])
        await c.post(K + "/control/move", json={"name": "NIFTY", "to": up, "seconds": 4})
        log(f"moved NIFTY to {up:.1f}")

        async def t1():  # target 1 is done once the booking sale has filled (a broker without order pushes is polled)
            y = (await c.get(B + f"/api/trades/{t['id']}", headers=H)).json()
            return y if y["t1_done"] and y["open_qty"] < x["filled_qty"] else None

        y = await until(t1, 60, what="target 1")
        st = (await c.get(K + "/control/state")).json()
        sl = [o for o in st["orders"] if o["tag"].startswith(f"id{t['id']}S")]
        check("half booked at target 1, stop moved to entry", y["open_qty"] == x["filled_qty"] // 2 and abs(y["stop_now"] - x["entry_price"]) < 0.11,
              f"open {y['open_qty']}, stop now {y['stop_now']}, {NAME} SL qty {sl[-1]['quantity'] if sl else '?'} trigger {sl[-1]['trigger_price'] if sl else '?'}")

        down = x["index_entry"] - 0.5 * (x["index_entry"] - x["index_stop"])
        await c.post(K + "/control/move", json={"name": "NIFTY", "to": down, "seconds": 4})
        log(f"moved NIFTY to {down:.1f}")

        async def closed():
            z = (await c.get(B + f"/api/trades/{t['id']}", headers=H)).json()
            return z if z["state"] == "CLOSED" else None

        z = await until(closed, 60, what="trade close")
        check(f"closed by the breakeven stop at {NAME}", z["exit_reason"] == "BREAKEVEN", f"{z['exit_reason']} gross {z['gross_pnl']} charges {z['charges']} net {z['net_pnl']}")
        st = (await c.get(K + "/control/state")).json()
        check(f"never short at {NAME}", not st["violations"], "; ".join(st["violations"]))
        check(f"{NAME} position flat", not any(st["net"].values()), str(st["net"]))
        check(f"no orders refused by {NAME}", not st["rejections"], "; ".join(st["rejections"]))
        log("events:", " | ".join(f"{e['kind']}: {e['detail'][:60]}" for e in z["events"]))

        r = await c.post(B + "/api/kill", headers=H)
        check("kill switch", r.status_code == 200 and (await c.get(B + "/api/settings", headers=H)).json()["trading"]["mode"] == "OFF")

        news = (await c.get(B + "/api/news", headers=H)).json()
        check("news read and assessed by the model", any(nw["method"].startswith("deepseek") for nw in news),
              "; ".join(f"{nw['headline'][:40]} ({nw['impact']:+d}, {nw['verification']}, {nw['priced_in']})" for nw in news[:3]))
        det = (await c.get(B + "/api/index/NIFTY", headers=H)).json()
        dd = det["detail"]
        check("index detail complete", dd["technical"] and dd["levels"] and dd["thirty_day"] and len(det["candles"]["m5"]) > 50,
              f"{len(dd['levels']['supports'])} supports, {len(dd['levels']['resistances'])} resistances, regime {dd['technical']['regime']}")
        m = (await c.get(B + "/api/models", headers=H)).json()
        check("model catalogue and scoreboard", len(m["catalog"]) >= 2 and m["scoreboard"],
              "; ".join(f"{s['model'].split('/')[-1]}: {s['calls']} calls ${s['cost_usd']}" for s in m["scoreboard"]))
        perf = (await c.get(B + "/api/performance", headers=H)).json()
        check("performance report", perf["trades"] >= 1, f"net {perf['net']}")
        al = (await c.get(B + "/api/alerts", headers=H)).json()
        check("alerts raised", {"TRADE", "EXIT"} <= {a["kind"] for a in al}, ", ".join(sorted({a["kind"] for a in al})))
        await asyncio.sleep(2)
        wst.cancel()
        check("live socket streamed", msgs["ticks"] > 5 and msgs["analysis"] > 3 and msgs["trade"] > 2, dict(msgs))

    fails = [r for r in results if not r[1]]
    log(f"{len(results) - len(fails)}/{len(results)} checks passed")
    sys.exit(1 if fails else 0)


asyncio.run(main())
