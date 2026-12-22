"""The fact sheet a model reads before deciding. Every line has an id; a model must cite ids for what it relies on,
and the app rejects an answer that cites facts that do not exist."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

import numpy as np

from ..analysis import options as O
from ..analysis.bars import Bars, resample
from ..analysis.options import percentile_rank
from ..analysis.snapshot import Snapshot
from ..clock import expiry_datetime, ist_day
from ..domain import INDICES, IST, VIX_KEY, IndexCode, OptionChain, fut_key, opt_key
from ..hub import Hub
from ..signals.charges import round_trip_per_unit
from ..signals.contracts import is_monthly_only, pick_expiry

SQUARE_OFF = time(15, 5)


@dataclass(slots=True)
class Candidate:
    id: str
    side: str
    strike: float
    expiry: Any
    lot_size: int
    key: str
    symbol: str | None
    ltp: float | None
    bid: float
    ask: float
    iv: float
    delta: float
    theta: float | None
    oi: float | None
    volume: int | None
    spread_pct: float
    cost_per_unit: float


@dataclass(slots=True)
class Packet:
    index: IndexCode
    ts: datetime
    spot: float
    atr15: float
    forward: float
    expiry: Any
    lot_size: int
    exchange: str
    facts: list[dict[str, str]] = field(default_factory=list)
    candidates: dict[str, Candidate] = field(default_factory=dict)
    id: int | None = None

    def add(self, group: str, text: str) -> str:
        fid = f"F{len([f for f in self.facts if f['id'].startswith('F')]) + 1}"
        self.facts.append({"id": fid, "group": group, "text": text})
        return fid

    def table(self, title: str, text: str) -> str:
        bid = f"B{len([f for f in self.facts if f['id'].startswith('B')]) + 1}"
        self.facts.append({"id": bid, "group": "bars", "text": f"{title}\n{text}"})
        return bid

    def ids(self) -> set[str]:
        return {f["id"] for f in self.facts} | set(self.candidates)

    def render(self) -> str:
        out, group = [], None
        for f in self.facts:
            if f["group"] != group:
                group = f["group"]
                out.append(f"\n## {group.upper()}")
            out.append(f"[{f['id']}] {f['text']}")
        return "\n".join(out).strip()

    def as_json(self) -> dict[str, Any]:
        return {
            "index": self.index, "ts": self.ts, "spot": self.spot, "atr15": self.atr15, "forward": self.forward, "expiry": self.expiry,
            "lot_size": self.lot_size, "exchange": self.exchange, "facts": self.facts,
            "candidates": {k: {f: getattr(c, f) for f in c.__slots__} for k, c in self.candidates.items()},
        }


def _n(x: float | None, nd: int = 1) -> str:
    return "n/a" if x is None or not np.isfinite(x) else f"{x:,.{nd}f}"


def _bars(b: Bars, n: int, with_vol: bool = True) -> str:
    b = b.tail(n)
    rows = ["time(IST) | open | high | low | close" + (" | futures volume" if with_vol else "")]
    for i in range(len(b)):
        t = b.at(i).astimezone(IST)
        stamp = f"{t:%d %b}" if b.minutes == 1440 else f"{t:%H:%M}"
        row = f"{stamp} | {b.o[i]:.1f} | {b.h[i]:.1f} | {b.l[i]:.1f} | {b.c[i]:.1f}"
        rows.append(row + (f" | {b.v[i]:,.0f}" if with_vol else ""))
    return "\n".join(rows)


def trade_expiry(hub: Hub, code: IndexCode, now: datetime) -> Any:
    exps = hub.expiries(code, ist_day(now))
    return pick_expiry(exps, ist_day(now), hub.clock, hub.params, is_monthly_only(exps)) if exps else None


def candidates(hub: Hub, chain: OptionChain, now: datetime, fwd: float) -> list[Candidate]:
    """Tradable strikes near the money, both sides: in-the-money, at-the-money and out-of-the-money by delta."""
    p = hub.params
    lot = chain.lot_size
    exchange = "BSE" if INDICES[chain.index].exchange == "BSE" else "NSE"
    out: list[Candidate] = []
    for side in ("CE", "PE"):
        pool = []
        for q in chain.quotes:
            if q.side != side or q.delta is None or q.iv is None or not q.bid or not q.ask or q.spread_pct is None:
                continue
            if q.spread_pct > p.max_spread_pct or (q.oi or 0) < p.min_oi_lots * lot or (q.volume or 0) < p.min_volume_lots * lot:
                continue
            if q.ask < p.min_premium or not 0.25 <= abs(q.delta) <= 0.80:
                continue
            pool.append(q)
        pool.sort(key=lambda q: abs(abs(q.delta or 0) - 0.5))
        for q in sorted(pool[:3], key=lambda q: -abs(q.delta or 0)):
            c = next((c for c in hub.option_contracts(chain.index, chain.expiry) if c.strike == q.strike and c.kind == side), None)
            out.append(Candidate(
                "", side, q.strike, chain.expiry, lot, opt_key(chain.index, chain.expiry, q.strike, side), c.symbol if c else q.symbol,
                q.ltp, float(q.bid), float(q.ask), float(q.iv), float(q.delta or 0), q.theta, q.oi, q.volume, float(q.spread_pct),
                round_trip_per_unit(float(q.ask), lot, chain.expiry, side, exchange, ist_day(now)),
            ))
    for i, c in enumerate(out, 1):
        c.id = f"C{i}"
    return out


def build_packet(hub: Hub, snap: Snapshot, chain: OptionChain, news: list[dict[str, Any]], now: datetime) -> Packet | None:
    """None when the inputs are not good enough to decide on."""
    code = snap.code
    spot, atr = snap.spot, snap.atr15
    if spot is None or atr is None or snap.tech is None or snap.levels is None:
        return None
    t = O.years_to(expiry_datetime(chain.expiry), now)
    fwd = O.fill_greeks(chain, hub.risk_free, now)
    spec = INDICES[code]
    pk = Packet(code, now, spot, atr, fwd, chain.expiry, chain.lot_size, "BSE" if spec.exchange == "BSE" else "NSE")
    local = now.astimezone(IST)
    tk = snap.tick

    # ---- price
    chg = (spot - tk.prev_close) if tk and tk.prev_close else None
    pk.add("price", f"{spec.name} last {spot:,.2f} at {local:%H:%M:%S} IST ({snap.status}); previous close {_n(tk.prev_close if tk else None, 2)}; "
                    f"change {_n(chg, 2)} ({_n(chg / tk.prev_close * 100 if chg is not None and tk and tk.prev_close else None, 2)}%)")
    if tk and tk.open:
        pk.add("price", f"Today open {tk.open:,.1f}, high {_n(tk.high)}, low {_n(tk.low)}; range so far {_n((tk.high or 0) - (tk.low or 0))} points")
    if snap.vwap:
        pk.add("price", f"Session VWAP (index prices, futures volume) {snap.vwap:,.1f}; price is {spot - snap.vwap:+,.1f} points from it "
                        f"({(spot - snap.vwap) / atr:+.2f} x 15m ATR)")
    fut = hub.ticks.get(fut_key(code))
    if fut:
        pk.add("price", f"Near-month future {fut.ltp:,.1f}; premium over spot {fut.ltp - spot:+,.1f} points; open interest {_n(fut.oi, 0)}")
    vix = hub.ticks.get(VIX_KEY)
    if vix:
        rank = percentile_rank(hub.vix_history, vix.ltp)
        pk.add("price", f"India VIX {vix.ltp:.2f} (previous close {_n(vix.prev_close, 2)}); higher than {_n(rank, 0)}% of the last year's closes")

    # ---- session
    so = datetime.combine(local.date(), SQUARE_OFF, IST)
    cut = datetime.combine(local.date(), hub.params.clock("entry_to"), IST)
    pk.add("session", f"Time {local:%H:%M} IST, {hub.clock.phase(now)}. Square-off at 15:05 is {max(0, int((so - local).total_seconds() // 60))} minutes away; "
                      f"no new entries after {cut:%H:%M} ({max(0, int((cut - local).total_seconds() // 60))} minutes away)")
    sessions = 0
    d = ist_day(now)
    while d < chain.expiry:
        d = hub.clock.next_trading_day(d)
        sessions += 1
    pk.add("session", f"Tradable expiry {chain.expiry:%a %d %b %Y}: {sessions} more session(s) after today; lot size {chain.lot_size}; "
                      f"{t * 365:.1f} calendar days to expiry")
    soon = [e for e in hub.events if now - timedelta(hours=1) <= e["starts_at"] <= now + timedelta(hours=6) and e["importance"] >= 2]
    if soon:
        for e in soon[:5]:
            mins = int((e["starts_at"] - now).total_seconds() // 60)
            when = f"in {mins} min" if mins >= 0 else f"{-mins} min ago"
            pk.add("session", f"Scheduled: {e['title']} ({e['country']}) {when}, at {e['starts_at'].astimezone(IST):%H:%M} IST")
    else:
        pk.add("session", "No high-impact scheduled event in the next 6 hours")

    # ---- technical
    tv = snap.tech
    pk.add("technical", f"Multi-timeframe technical score {tv.score:+.0f} (-100 to +100), trend {tv.trend}, strength {tv.strength} "
                        f"(ADX 15m {_n(tv.adx)}), {tv.agreement * 100:.0f}% of timeframe weight agrees; regime {tv.regime}: {'; '.join(tv.reasons)}")
    for name, f in tv.timeframes.items():
        intraday = f"VWAP {_n(f['vwap'])}, futures volume {_n(f['relative_volume'], 2)}x normal for the time of day, " if name != "1D" else ""
        pk.add("technical", f"{name}: score {f['score']:+d}, close {_n(f['close'])}, EMA20 {_n(f['ema20'])}, EMA50 {_n(f['ema50'])}, RSI {_n(f['rsi'])}, "
                            f"MACD hist {_n(f['macd_hist'], 2)}, ADX {_n(f['adx'])}, ATR {_n(f['atr'])}, Bollinger {_n(f['bb_low'])}/{_n(f['bb_mid'])}/{_n(f['bb_high'])}, "
                            f"{intraday}swings {f['structure']}")
    if snap.setup:
        s = snap.setup
        side = {1: "call side", -1: "put side"}.get(s.direction, "")
        pk.add("technical", f"Rule-based breakout screen ({side}): {s.action}. " + "; ".join(f"{c.label}: {c.state} ({c.detail})" for c in s.checklist))

    # ---- levels
    lv = snap.levels
    for side, xs in (("Support", lv.supports[:4]), ("Resistance", lv.resistances[:4])):
        for x in xs:
            vol = {True: "volume confirmed", False: "no volume confirmation", None: "volume unknown"}[x.volume_confirmed]
            pk.add("levels", f"{side} {x.price:,.1f} (zone {x.low:,.1f}-{x.high:,.1f}), {x.price - spot:+,.0f} pts away, strength {x.strength:.0f}/100, "
                             f"{x.touches} touches, {x.holds} holds, {vol}, {x.status}; from {', '.join(x.sources[:3])}")
    refs = ", ".join(f"{k.replace('_', ' ')} {v:,.1f}" for k, v in lv.refs.items() if not k.startswith("pivot"))
    pk.add("levels", f"Reference prices: {refs}")
    piv = ", ".join(f"{k[6:]} {v:,.1f}" for k, v in lv.refs.items() if k.startswith("pivot"))
    if piv:
        pk.add("levels", f"Floor pivots from the previous session: {piv}")
    for z in lv.demand[:2] + lv.supply[:2]:
        pk.add("levels", f"{z.kind.title()} zone {z.low:,.1f}-{z.high:,.1f}, formed {z.formed.astimezone(IST):%d %b %H:%M}, "
                         f"{'untested' if z.fresh else 'tested'}, volume {'confirmed' if z.volume_confirmed else 'not confirmed'}")

    # ---- 30 sessions
    th = snap.thirty
    if th:
        pk.add("history", f"Last {th['sessions']} sessions ({th['from']} to {th['to']}): change {th['change_pct']:+.2f}%, high {th['high']:,.1f} on {th['high_date']}, "
                          f"low {th['low']:,.1f} on {th['low_date']}, {th['up_days']} up / {th['down_days']} down days, average daily range {_n(th['average_range'])}, "
                          f"annualised volatility {_n(th['volatility_annual_pct'])}%")
        pk.add("history", f"Daily swing highs {' '.join(th['swing_highs'][-4:]) or 'none'}, swing lows {' '.join(th['swing_lows'][-4:]) or 'none'}; "
                          f"Fibonacci retracements of the 30-session {th['fibonacci_leg']} leg: " + ", ".join(f"{k} {v:,.1f}" for k, v in th["fibonacci"].items()))

    # ---- options
    v = snap.view
    if v:
        walls = f"call writers strongest at {', '.join(f'{w['strike']:g} (OI {w['oi']:,.0f}, change {w['oi_change']:+,.0f})' for w in v.call_writing[:2])}; " \
                f"put writers at {', '.join(f'{w['strike']:g} (OI {w['oi']:,.0f}, change {w['oi_change']:+,.0f})' for w in v.put_writing[:2])}"
        pk.add("options", f"Nearest-expiry chain: ATM {v.atm:g}, ATM IV {_n(v.atm_iv)}%, PCR (OI) {_n(v.pcr_oi, 2)}, PCR (volume) {_n(v.pcr_volume, 2)}, "
                          f"max pain {_n(v.max_pain, 0)}, ATM straddle {_n(v.expected_move)} points (market's expected move to expiry)")
        pk.add("options", walls)
        pk.add("options", f"Option positioning score {_n(v.score, 0)} (-100 to +100): {'; '.join(v.reasons) or 'n/a'}" + (f". Note: {'; '.join(v.notes)}" if v.notes else ""))
        near = sorted(v.buildups.items(), key=lambda kv: abs(float(kv[0]) - spot))[:6]
        if near:
            pk.add("options", "Since yesterday, by strike: " + "; ".join(f"{k} {', '.join(f'{s} {b.lower().replace('_', ' ')}' for s, b in sides.items())}" for k, sides in near))
        if v.skew is not None:
            pk.add("options", f"Skew: 25-delta put IV minus call IV {v.skew:+.1f} points")

    # ---- candidate contracts
    cands = candidates(hub, chain, now, fwd)
    if not cands:
        return None
    for c in cands:
        pk.candidates[c.id] = c
        pk.facts.append({"id": c.id, "group": "contracts", "text":
            f"{c.side} {c.strike:g} expiring {c.expiry:%d %b}: bid {c.bid:.2f} / offer {c.ask:.2f} (spread {c.spread_pct:.1f}%), last {_n(c.ltp, 2)}, "
            f"IV {c.iv:.1f}%, delta {c.delta:+.2f}, theta {_n(c.theta, 2)} per day, OI {_n(c.oi, 0)}, volume {_n(c.volume, 0)}, "
            f"round-trip costs {c.cost_per_unit:.2f} per unit"})

    # ---- news
    nc = hub.news.get(code)
    if nc and nc.score is not None:
        pk.add("news", f"News score for {spec.name} {nc.score:+.0f} (-100 to +100) from {nc.detail.get('stories', 0)} stories in play: {nc.reason}")
    for s in news[:8]:
        age = int((now - s["published_at"]).total_seconds() // 60)
        pts = f" Key points: {'; '.join(s['key_points'])}." if s.get("key_points") else ""
        pk.add("news", f"{age} min ago, {s['source']}{' and others' if s['source_count'] > 1 else ''}: \"{s['headline']}\" — effect on {spec.name} "
                       f"{s['impact_by_index'].get(code.value, 0):+d}, {s['horizon'].lower().replace('_', ' ')}, {s['verification'].lower().replace('_', ' ')}, "
                       f"{s['priced_in'].lower().replace('_', ' ')}.{pts}")
    if not news:
        pk.add("news", "No relevant news in the last 12 hours")

    # ---- global and flows
    comps = {c.name: c for c in snap.components}
    g = comps.get("global")
    if g and g.score is not None:
        pk.add("global", f"Global cues score {g.score:+.0f}: {g.reason}")
        for it in g.detail.get("items", [])[:8]:
            pk.add("global", f"{it['name']} {it['change_pct']:+.2f}% ({it['why']})")
    else:
        pk.add("global", "Overseas markets: not available")
    inst = comps.get("institutional")
    if inst and inst.score is not None:
        dd = inst.detail
        pk.add("flows", f"{inst.reason}. DII net {_n(dd.get('dii_cash_net_cr'), 0)} cr; FII 5-day net {_n(dd.get('fii_5d_net_cr'), 0)} cr")

    f = snap.fused
    if f.get("overall") is not None:
        parts = ", ".join(f"{k} {v['score']:+.0f}" for k, v in f["components"].items() if v["score"] is not None)
        pk.add("score", f"Unified score {f['overall']:+.0f} ({f['outlook']}), coverage {f['coverage'] * 100:.0f}%: {parts}")

    # ---- bars
    pk.table("Last 24 five-minute bars", _bars(snap.m5, 24))
    pk.table("Last 16 fifteen-minute bars", _bars(resample(snap.m5, 15).closed(now), 16))
    pk.table("Last 10 sessions", _bars(snap.daily, 10, with_vol=False))
    return pk


def position_facts(pk: Packet, tr: dict[str, Any], bid: float | None, now: datetime) -> None:
    """Extra lines for managing an open trade."""
    held = int((now - tr["entered_at"]).total_seconds() // 60) if tr.get("entered_at") else 0
    entry = tr["entry_price"] or tr["entry_limit"]
    risk = entry - tr["stop_loss"]
    r_now = (bid - entry) / risk if bid and risk > 0 else None
    pk.facts.append({"id": "P1", "group": "position", "text":
        f"Open {tr['action']} {tr['symbol']}: {tr['open_qty']} units bought at {entry:.2f}; best bid now {_n(bid, 2)}; "
        f"P&L {_n((bid - entry) * tr['open_qty'] if bid else None, 0)} rupees ({_n(r_now, 2)} R)"})
    pk.facts.append({"id": "P2", "group": "position", "text":
        f"Index stop {tr['index_stop']:,.1f} (option stop now {tr['stop_now']:.2f}); targets {tr['index_target1']:,.1f} / {tr['index_target2']:,.1f} "
        f"(option {tr['target1']:.2f} / {tr['target2']:.2f}); first target {'already booked' if tr['t1_done'] else 'not reached'}"})
    pk.facts.append({"id": "P3", "group": "position", "text":
        f"Held {held} minutes of a planned maximum {tr['max_hold_min']}; highest premium {_n(tr.get('high_price'), 2)}, lowest {_n(tr.get('low_price'), 2)}; "
        f"original thesis: {tr['plan'].get('thesis', '')}"})
