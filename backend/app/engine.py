"""Starts and connects everything: data, analysis, news, models, the trading desk and alerts."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, time, timedelta
from typing import Any

import asyncpg
import numpy as np

from .alerts.push import FCM, Alerts
from .analysis import options as O
from .analysis.bars import Bars
from .analysis.snapshot import Snapshot, analyse_index, card
from .brain import decide
from .brain.hf import Call, HuggingFace
from .brain.packet import Packet, build_packet, position_facts, trade_expiry
from .brain.shadow import Shadow, ShadowBook
from .bus import Bus
from .clock import expiry_datetime, ist_day
from .config import Settings
from .db import get_setting
from .domain import INDICES, IST, IndexCode, Phase, idx_key, utcnow
from .hub import Hub, supervise
from .ingest import chains as chains_mod
from .ingest import markets
from .ingest.candles import BarBuilder, SeriesStore, load_history, reconcile
from .ingest.stream import fan_out, flush_bars, run_stream
from .kite_session import BrokerSession
from .news.engine import NewsEngine
from .providers.base import ProviderError
from .providers.kite import KiteProvider
from .providers.upstox import UpstoxAuth, UpstoxProvider
from .trading.broker import Broker, KiteBroker, UpstoxBroker, tick_down
from .trading.desk import Desk, Trade
from .trading.limits import TradingConfig

log = logging.getLogger(__name__)


class Engine:
    def __init__(self, s: Settings, pool: asyncpg.Pool, bus: Bus):
        self.s, self.pool, self.bus = s, pool, bus
        # One broker logs in, streams prices and takes the orders. Its provider is the one whose instruments trade.
        self.broker_name = s.broker_name
        self.broker_provider = "upstox" if s.broker == "upstox" else "kite"
        self.session = BrokerSession(pool, s.secret_key.get_secret_value(), self.broker_provider)
        analytics = s.upstox_access_token.get_secret_value() if s.upstox_access_token else None
        providers: dict[str, Any] = {}
        self.kite: KiteProvider | None = None
        self.live: Broker
        if s.broker == "zerodha":
            self.kite = KiteProvider(s.kite_api_key, s.kite_api_secret.get_secret_value(), self.session.token, base_url=s.kite_base_url,
                                     ws_url=s.kite_ws_url, login_url=s.kite_login_url)
            providers["kite"] = self.kite
            if analytics:
                providers["upstox"] = UpstoxProvider(analytics, base_url=s.upstox_base_url, ws_url=s.upstox_ws_url, assets_url=s.upstox_assets_url)
            self.login: Any = self.kite
            self.live = KiteBroker(s.kite_api_key, self.session.token, s.kite_base_url, ipv4_only=s.orders_ipv4)
        else:
            async def upstox_token() -> str | None:
                return await self.session.token() or analytics  # the day's login, else the read-only token for prices

            providers["upstox"] = UpstoxProvider(upstox_token, base_url=s.upstox_base_url, ws_url=s.upstox_ws_url, assets_url=s.upstox_assets_url)
            self.login = UpstoxAuth(s.upstox_api_key, s.upstox_api_secret.get_secret_value(), base_url=s.upstox_base_url,
                                    login_url=s.upstox_login_url, redirect_url=s.upstox_callback)
            self.live = UpstoxBroker(self.session.token, s.upstox_base_url, s.upstox_hft_url, s.upstox_algo_name, ipv4_only=s.orders_ipv4)
        self.hub = Hub(s, pool, bus, providers)
        self.store = SeriesStore()
        self.builder = BarBuilder(self.hub.clock)
        fcm = FCM(s.fcm_credentials_file, s.fcm_base_url, s.google_token_url) if s.fcm_credentials_file else None
        self.alerts = Alerts(pool, bus, fcm)
        self._spent: tuple[float, float] = (0.0, 0.0)
        self.hf = HuggingFace(s.hf_token.get_secret_value(), s.hf_base_url, budget_usd=s.hf_daily_budget_usd,
                              spent_today=self.spent_today, record=self._record_call, bill_to=s.hf_bill_to)
        quote = self.hub.ticks.get
        self.desk = Desk(pool, bus, self.hub.clock, self.alerts, quote, self._spot, self.live, self._close5)
        self.desk.broker_name = self.broker_name
        self.shadows = ShadowBook(pool, quote, self._spot, self._close5)
        self.models: dict[str, Any] = {"scout": s.scout_model, "decider": s.decider_model, "manage": s.manage_model, "news": s.news_model, "shadows": []}
        self.news = NewsEngine(pool, bus, self.alerts, self.hf, lambda: self.models["news"], self._bars1, self._daily_atr, self.hub.news, s.news_poll_s)
        self.hub.tick_waiters += [self.desk.on_tick, self.shadows.on_tick]
        if self.kite is not None:
            self.kite.on_order = self.desk.on_order_update
        self.snaps: dict[IndexCode, Snapshot] = {}
        self.last_call: dict[IndexCode, dict[str, Any]] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.data_started = False
        self.session_changed = asyncio.Event()
        self.session.listeners.append(self.session_changed.set)
        self.cycle_note: dict[str, Any] = {}

    # ---------- small accessors ----------

    def _spot(self, code: str | IndexCode) -> float | None:
        return self.hub.spot(IndexCode(code))

    def _close5(self, code: str | IndexCode) -> float | None:
        snap = self.snaps.get(IndexCode(code))
        return float(snap.m5.c[-1]) if snap and len(snap.m5) else None

    def _bars1(self, code: IndexCode) -> Bars:
        return self.store.bars(idx_key(code), "1m").tail(900)

    def _daily_atr(self, code: IndexCode) -> float | None:
        d = self.store.daily(idx_key(code), ist_day(utcnow())).tail(14)
        return float((d.h - d.l).mean()) if len(d) >= 5 else None

    async def spent_today(self) -> float:
        now = asyncio.get_running_loop().time()
        if now - self._spent[1] > 20:
            start = datetime.combine(ist_day(utcnow()), time(0), IST)
            v = await self.pool.fetchval("SELECT COALESCE(sum(cost_usd),0) FROM model_calls WHERE ts >= $1", start)
            self._spent = (float(v), now)
        return self._spent[0]

    async def _record_call(self, c: Call) -> None:
        await self.pool.execute(
            "INSERT INTO model_calls (purpose, model, provider, ok, error, latency_ms, tokens_in, tokens_out, cost_usd, ts) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
            c.purpose, c.model, c.provider, c.ok, c.error[:300], c.latency_ms, c.tokens_in, c.tokens_out, c.cost_usd, utcnow(),
        )
        self._spent = (self._spent[0] + c.cost_usd, self._spent[1])
        if not c.ok and ("credits" in c.error or "budget" in c.error or "auth" in c.error):
            await self.alerts.send("SYSTEM", "AI models are not available", c.error, dedupe=f"hf:{c.error[:20]}", within=timedelta(hours=3))

    def task(self, name: str, run: Callable[[], Awaitable[None]], supervised: bool = True) -> None:
        old = self.tasks.get(name)
        if old and not old.done():
            old.cancel()
        coro = supervise(self.hub, name, run) if supervised else run()
        self.tasks[name] = asyncio.create_task(coro, name=name)

    # ---------- start ----------

    async def start(self) -> None:
        await self.session.load()
        await self.load_settings()
        await self.shadows.expire_all()
        self.task("news", self.news.run)
        self.task("calendar", lambda: markets.calendar_loop(self.hub))
        self.task("desk", self.desk.run)
        self.task("reminders", self.reminders)
        self.task("bootstrap", self.bootstrap, supervised=False)

    async def stop(self) -> None:
        for t in self.tasks.values():
            t.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        await self.hf.close()
        await self.live.close()
        if isinstance(self.login, UpstoxAuth):
            await self.login.close()
        for p in self.hub.providers.values():
            await p.close()

    async def load_settings(self) -> None:
        tr = await get_setting(self.pool, "trading")
        if tr:
            try:
                self.desk.cfg = TradingConfig.from_dict(tr)
            except ValueError as e:
                log.warning("saved trading settings ignored: %s", e)
        m = await get_setting(self.pool, "models")
        if m:
            self.models.update({k: v for k, v in m.items() if k in self.models})
        b = await get_setting(self.pool, "budget_usd")
        if b:
            self.hf.budget = float(b)
        a = await get_setting(self.pool, "alerts")
        if a:
            self.alerts.enabled.update({k: bool(v) for k, v in a.items() if k in self.alerts.enabled})

    async def bootstrap(self) -> None:
        """Market data needs a contract master. Zerodha's needs the day's login; Upstox publishes its own openly."""
        while not self.data_started:
            try:
                if self.broker_provider == "upstox" and not (self.session.connected or self.s.upstox_access_token):
                    # Upstox publishes its contract list openly, but history and prices need the day's login.
                    raise ProviderError("prices and history need today's login")
                await markets.load_contracts(self.hub)
            except ProviderError as e:
                await self.bus.health("market_data", False, f"Waiting for a {self.broker_name} login: {e}")
                self.session_changed.clear()
                try:
                    await asyncio.wait_for(self.session_changed.wait(), timeout=60)
                except TimeoutError:
                    pass
                continue
            await load_history(self.hub, self.store)
            self.data_started = True
            self.task("feed", lambda: run_stream(self.hub, self.store, self.builder))
            self.task("bars", lambda: flush_bars(self.hub, self.store, self.builder))
            self.task("fanout", lambda: fan_out(self.hub))
            self.task("reconcile", lambda: reconcile(self.hub, self.store))
            self.task("chains", lambda: chains_mod.resync(self.hub))
            self.task("chain_analysis", lambda: chains_mod.analyse(self.hub))
            self.task("global", lambda: markets.global_loop(self.hub, self.store))
            self.task("flows", lambda: markets.flows_loop(self.hub))
            self.task("contracts", lambda: markets.contracts_daily(self.hub))
            self.task("analysis", self.analysis_loop)
            self.task("decisions", self.decision_loop)
            self.task("shadows", self.shadow_loop)
            self.task("session", self.session_watch)
            await self.bus.health("market_data", True, f"Contracts and history loaded from {self.hub.contracts[0].provider if self.hub.contracts else '?'}")

    async def session_watch(self) -> None:
        """After the day's login, move the contract master and the live feed onto the broker (orders need its instruments)."""
        bp = self.broker_provider
        while True:
            self.session_changed.clear()
            await self.session_changed.wait()
            if self.session.connected and (not self.hub.contracts or self.hub.contracts[0].provider != bp):
                try:
                    await markets.load_contracts(self.hub)
                except ProviderError as e:
                    log.warning("contracts after login: %s", e)
            if self.session.connected and self.hub.feed_name != bp:
                self.task("feed", lambda: run_stream(self.hub, self.store, self.builder))

    # ---------- analysis ----------

    async def analysis_loop(self) -> None:
        while True:
            now = utcnow()
            live = self.hub.clock.is_fno_live(now)
            for code in INDICES:
                try:
                    snap = analyse_index(self.hub, self.store, code, now)
                except Exception:
                    log.exception("analysis of %s failed", code)
                    continue
                prev = self.snaps.get(code)
                self.snaps[code] = snap
                c = card(snap, self.last_call.get(code))
                await self.bus.set_state(f"card:{code}", c)
                await self.bus.publish("analysis", c)
                await self._level_alerts(snap, prev)
            await asyncio.sleep(3 if live else 30)

    async def _level_alerts(self, snap: Snapshot, prev: Snapshot | None) -> None:
        if snap.levels is None or snap.spot is None or snap.status != "LIVE":
            return
        name = INDICES[snap.code].name
        for side in ("SUPPORT", "RESISTANCE"):
            lv = snap.levels.major(side)
            if lv and lv.strength >= 60 and abs(snap.spot / lv.price - 1) <= 0.0015:
                await self.alerts.send("LEVEL", f"{name} near major {side.lower()} {lv.price:,.0f}",
                                       f"Index at {snap.spot:,.1f}; level strength {lv.strength:.0f}, {lv.touches} touches.", index=snap.code,
                                       dedupe=f"lvl:{snap.code}:{side}:{lv.price:.0f}:{ist_day(snap.ts)}", within=timedelta(hours=8))
        if snap.tech and prev and prev.tech and snap.tech.regime != prev.tech.regime and snap.tech.regime in ("BREAKOUT", "BREAKDOWN"):
            await self.alerts.send("LEVEL", f"{name}: confirmed {snap.tech.regime.lower()}", "; ".join(snap.tech.reasons), index=snap.code,
                                   dedupe=f"regime:{snap.code}:{snap.tech.regime}:{snap.ts:%Y%m%d%H}", within=timedelta(hours=1))

    # ---------- decisions ----------

    async def decision_loop(self) -> None:
        """At every five-minute bar close (plus a few seconds for the bar to settle)."""
        while True:
            now = utcnow()
            nxt = now.replace(second=0, microsecond=0) + timedelta(minutes=5 - now.minute % 5, seconds=12)
            await asyncio.sleep(max(1.0, (nxt - now).total_seconds()))
            now = utcnow()
            if not self.hub.clock.is_index_live(now):
                continue
            try:
                if now.astimezone(IST).minute % 10 == 0:
                    await self.manage_open(now)
                await self.cycle(now)
            except Exception:
                log.exception("decision cycle failed")

    def chain_for(self, code: IndexCode, now: datetime) -> Any:
        exp = trade_expiry(self.hub, code, now)
        ch = self.hub.chains.get((code, exp)) if exp else None
        if ch is None or now - ch.ts > timedelta(minutes=3):
            return None
        return chains_mod.merge_ticks(self.hub, ch)

    async def packet(self, code: IndexCode, now: datetime) -> Packet | str:
        snap = self.snaps.get(code)
        if snap is None or now - snap.ts > timedelta(seconds=20):
            return "Analysis not ready"
        if snap.status != "LIVE":
            return f"Prices are {snap.status.lower()}"
        chain = self.chain_for(code, now)
        if chain is None:
            return "Option chain not ready"
        stories = await self.news.recent(hours=12, index=code.value, limit=8)
        pk = build_packet(self.hub, snap, chain, [s for s in stories if s["relevant"]], now)
        if pk is None:
            return "Not enough data or no tradable contract"
        pk.id = await self.pool.fetchval("INSERT INTO packets (ts, index_code, payload) VALUES ($1,$2,$3) RETURNING id", now, code.value, pk.as_json())
        return pk

    async def save(self, pk: Packet, v: decide.Verdict, outcome: str = "") -> int:
        v.decision_id = await self.pool.fetchval(
            "INSERT INTO decisions (packet_id, index_code, role, model, action, confidence, valid, outcome, payload, ts) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) RETURNING id",
            pk.id, pk.index.value, v.role, v.model, v.action, v.plan.confidence if v.plan else 0, v.valid, outcome or v.summary(), v.payload(), pk.ts,
        )
        return v.decision_id

    async def cycle(self, now: datetime) -> None:
        cfg, p = self.desk.cfg, self.hub.params
        local = now.astimezone(IST).time()
        if cfg.mode == "OFF":
            self.cycle_note = {"at": now, "note": "Trading is off; models are not consulted"}
            return
        if not p.clock("entry_from") <= local <= p.clock("entry_to"):
            self.cycle_note = {"at": now, "note": f"Outside the entry window {p.entry_from}-{p.entry_to}"}
            return
        if any(t.origin == "desk" and t.state in ("PROPOSED", "ENTERING", "OPEN", "EXITING") for t in self.desk.trades.values()):
            self.cycle_note = {"at": now, "note": "A trade is in progress; no new ideas until it is closed"}
            return
        event = next((e for e in self.hub.events if e["importance"] >= 3 and now <= e["starts_at"] <= now + timedelta(minutes=30)), None)
        if event:
            self.cycle_note = {"at": now, "note": f"No new trades before {event['title']} at {event['starts_at'].astimezone(IST):%H:%M}"}
            return
        packets: list[Packet] = []
        notes: dict[str, str] = {}
        for code in INDICES:
            if code.value not in cfg.indices:
                continue
            pk = await self.packet(code, now)
            if isinstance(pk, str):
                notes[code.value] = pk
            else:
                packets.append(pk)
        r, rr = self.hub.risk_free, p.min_risk_reward
        scouts = await asyncio.gather(*(decide.ask(self.hf, self.models["scout"], "scout", pk, min_rr=rr, risk_free=r, now=now) for pk in packets))
        order = sorted(zip(packets, scouts, strict=True), key=lambda x: -(x[1].plan.confidence if x[1].plan else 0))
        for pk, sv in order:
            await self.save(pk, sv)
            await self._shadow(pk, sv)
            dv = None
            if sv.valid and sv.plan and sv.plan.confidence >= 50:
                extra = [m for m in self.models["shadows"] if m not in (self.models["scout"], self.models["decider"])]
                results = await asyncio.gather(
                    decide.ask(self.hf, self.models["decider"], "decider", pk, min_rr=rr, risk_free=r, now=now),
                    *(decide.ask(self.hf, m, "shadow", pk, min_rr=rr, risk_free=r, now=now) for m in extra),
                )
                dv = results[0]
                for xv in results[1:]:
                    await self.save(pk, xv)
                    await self._shadow(pk, xv)
            ok, why = decide.agree(sv, dv, cfg.min_confidence)
            outcome = why
            if ok and dv is not None:
                res = await self._propose(pk, sv, dv)
                outcome = f"Traded (trade {res.id})" if isinstance(res, Trade) else f"Not traded: {res}"
            if dv is not None:
                await self.save(pk, dv, outcome)
                await self._shadow(pk, dv)
            final = dv if dv is not None else sv
            self.last_call[pk.index] = self._call_view(final, pk, outcome)
            notes[pk.index.value] = outcome
        self.cycle_note = {"at": now, "notes": notes}
        await self.bus.publish("cycle", self.cycle_note)

    def _call_view(self, v: decide.Verdict, pk: Packet, outcome: str) -> dict[str, Any]:
        pl, pr = v.plan, v.premiums
        return {
            "action": v.action, "model": v.model, "role": v.role, "confidence": pl.confidence if pl else 0, "at": pk.ts, "outcome": outcome,
            "summary": (pl.thesis[:300] if pl else v.error), "contract": pr.candidate.symbol if pr else None,
            "entry": pr.entry_limit if pr else None, "stop": pr.stop if pr else None, "target1": pr.target1 if pr else None,
            "target2": pr.target2 if pr else None, "index_stop": pl.stop if pl and pl.trade else None,
            "index_target1": pl.target1 if pl and pl.trade else None, "index_target2": pl.target2 if pl and pl.trade else None,
            "decision_id": v.decision_id, "packet_id": pk.id,
        }

    async def _propose(self, pk: Packet, sv: decide.Verdict, dv: decide.Verdict) -> Trade | str:
        assert dv.plan and dv.premiums
        c = dv.premiums.candidate
        k = next((x for x in self.hub.option_contracts(pk.index, c.expiry) if x.strike == c.strike and x.kind == c.side), None)
        if k is None:
            return "Contract not found in the instrument list"
        if self.desk.cfg.live and k.provider != self.broker_provider:
            return f"Live orders need the {self.broker_name} instrument list; log in to {self.broker_name}"
        exchange, symbol = k.symbol.split(":", 1) if ":" in k.symbol else (INDICES[pk.index].kite_fno_exchange, k.symbol)
        pl = dv.plan
        return await self.desk.propose(
            index=pk.index.value, model=dv.model, scout_id=sv.decision_id, decider_id=dv.decision_id, plan=pl.as_dict(),
            prem=dv.premiums.as_dict(), lot_size=k.lot_size, expiry=k.expiry, symbol=symbol, exchange=exchange, contract_key=k.provider_key,
            key=c.key, confidence=pl.confidence, valid_minutes=pl.valid_minutes, max_hold=pl.max_hold_minutes,
            index_levels={"entry": (pl.entry_low + pl.entry_high) / 2, "stop": pl.stop, "target1": pl.target1, "target2": pl.target2},
        )

    async def _shadow(self, pk: Packet, v: decide.Verdict) -> None:
        if not v.valid or v.plan is None or v.premiums is None or v.decision_id is None:
            return
        c = v.premiums.candidate
        self.shadows.add(Shadow(
            v.model, v.role, v.decision_id, pk.index.value, v.plan.action, c.key, v.plan.as_dict(), v.premiums.as_dict(), c.lot_size,
            "BFO" if pk.exchange == "BSE" else "NFO", c.symbol or c.key, c.strike, c.expiry, pk.ts, pk.ts + timedelta(minutes=v.plan.valid_minutes),
            v.plan.max_hold_minutes,
        ))

    async def shadow_loop(self) -> None:
        while True:
            await asyncio.sleep(1 if self.shadows.dirty else 5)
            if self.shadows.items:
                await self.shadows.step(utcnow())

    # ---------- managing an open trade ----------

    async def manage_open(self, now: datetime) -> None:
        for t in [t for t in self.desk.trades.values() if t.origin == "desk" and t.state == "OPEN"]:
            code = IndexCode(t.index_code)
            pk = await self.packet(code, now)
            if isinstance(pk, str):
                continue
            q = self.hub.ticks.get(t.key)
            position_facts(pk, t.row, q.bid if q else None, now)
            m = await decide.manage(self.hf, self.models["manage"] or self.models["decider"], pk)
            t.manage_note = m.reason or m.error
            if m.error:
                continue
            async with t.lock:
                await self.desk._event(t, f"MODEL_{m.action}", m.reason, {"evidence": m.evidence, "new_stop": m.new_stop, "packet_id": pk.id})
            if m.action == "EXIT_NOW":
                await self.desk.request_exit(t.id, "MODEL_EXIT")
            elif m.action == "TIGHTEN_STOP" and m.new_stop:
                trig = self._premium_at(t, pk, m.new_stop)
                d = 1 if t.action == "BUY_CE" else -1
                if trig and d * (m.new_stop - t.index_stop) > 0 and d * (pk.spot - m.new_stop) > 0:
                    async with t.lock:
                        if await self.desk.tighten(t, trig, m.reason):
                            await self.desk._save(t, index_stop=m.new_stop)

    def _premium_at(self, t: Trade, pk: Packet, level: float) -> float | None:
        ch = self.chain_for(IndexCode(t.index_code), utcnow())
        q = ch.get(t.strike, "CE" if t.action == "BUY_CE" else "PE") if ch else None
        if q is None or q.iv is None or not q.bid:
            return None
        tt = O.years_to(expiry_datetime(t.expiry), utcnow())
        fwd = O.implied_forward(ch, tt, self.hub.risk_free)
        model_now = O.price(fwd, t.strike, tt, q.iv, q.side, self.hub.risk_free)
        at = O.price(fwd + (level - pk.spot), t.strike, max(tt - 10 * 60 / O.YEAR_S, 60 / O.YEAR_S), q.iv, q.side, self.hub.risk_free)
        return tick_down(at + (q.bid - model_now))

    # ---------- reminders ----------

    async def reminders(self) -> None:
        while True:
            now = utcnow().astimezone(IST)
            if self.hub.clock.is_trading_day(now.date()) and time(8, 45) <= now.time() <= time(15, 0) and not self.session.connected:
                name = self.broker_name
                await self.alerts.send("LOGIN", f"Log in to {name}", f"Today's {name} login is needed for live orders. Open the app and tap Connect.",
                                       dedupe=f"login:{now.date()}", within=timedelta(hours=20))
            await asyncio.sleep(120)

    # ---------- views for the API ----------

    def phase(self) -> Phase:
        return self.hub.clock.phase(utcnow())

    def card(self, code: IndexCode) -> dict[str, Any]:
        snap = self.snaps.get(code)
        if snap is None:
            return {"code": code, "name": INDICES[code].name, "status": "UNAVAILABLE", "call": self.last_call.get(code)}
        return card(snap, self.last_call.get(code))

    def sentiment(self) -> dict[str, Any]:
        xs = [s.fused.get("overall") for s in self.snaps.values() if s.fused.get("overall") is not None]
        if not xs:
            return {"score": None, "label": "Not enough data"}
        from .analysis.fusion import outlook_label

        v = float(np.mean(xs))
        return {"score": round(v, 1), "label": outlook_label(v)}
