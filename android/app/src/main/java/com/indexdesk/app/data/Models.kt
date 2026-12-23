package com.indexdesk.app.data

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject

// Field names map to the server's snake_case JSON through the naming strategy in Api.json.
// Every field has a default, so a missing or new field on the server never breaks the app.

@Serializable data class Kite(val connected: Boolean = false, val expiresAt: String? = null, val user: String? = null, val loginNeeded: Boolean = false, val broker: String = "Zerodha")
@Serializable data class Feed(val provider: String? = null, val lastTickAt: String? = null, val flowing: Boolean = false, val phase: String? = null)
@Serializable data class Sentiment(val score: Double? = null, val label: String = "")
@Serializable data class Today(val mode: String = "PAPER", val trades: Int = 0, val realised: Double = 0.0, val unrealised: Double = 0.0)
@Serializable data class Budget(val spentUsd: Double = 0.0, val limitUsd: Double = 0.0)
@Serializable data class Cycle(val at: String? = null, val note: String? = null, val notes: Map<String, String>? = null)

@Serializable
data class Call(
    val action: String = "NO_TRADE", val model: String = "", val role: String = "", val confidence: Double = 0.0, val at: String? = null,
    val outcome: String = "", val summary: String? = null, val contract: String? = null, val entry: Double? = null, val stop: Double? = null,
    val target1: Double? = null, val target2: Double? = null, val indexStop: Double? = null, val indexTarget1: Double? = null,
    val indexTarget2: Double? = null, val decisionId: Long? = null, val packetId: Long? = null,
)

@Serializable
data class Card(
    val code: String = "", val name: String = "", val ltp: Double? = null, val change: Double? = null, val changePct: Double? = null,
    val open: Double? = null, val high: Double? = null, val low: Double? = null, val prevClose: Double? = null, val vwap: Double? = null,
    val status: String = "UNAVAILABLE", val updatedAt: String? = null, val trend: String? = null, val strength: String? = null,
    val regime: String? = null, val score: Double? = null, val outlook: String? = null, val confidence: Double? = null,
    val support: Double? = null, val resistance: Double? = null, val majorSupport: Double? = null, val majorResistance: Double? = null,
    val call: Call? = null,
)

@Serializable
data class GlobalRow(
    val code: String = "", val name: String = "", val group: String = "", val last: Double = 0.0, val prevClose: Double? = null,
    val changePct: Double? = null, val ts: String? = null, val source: String = "", val latencyS: Int = 0, val status: String = "",
)

@Serializable
data class NewsItem(
    val id: Long = 0, val headline: String = "", val summary: String? = null, val url: String? = null, val source: String = "",
    val sources: List<String>? = null, val sourceCount: Int = 1, val official: Boolean = false, val publishedAt: String? = null,
    val impact: Int = 0, val impactByIndex: Map<String, Int> = emptyMap(), val sentiment: String = "NEUTRAL", val horizon: String = "",
    val category: String = "", val verification: String = "", val pricedIn: String = "", val method: String = "",
    val keyPoints: List<String> = emptyList(), val rationale: String = "", val relevant: Boolean = true,
)

@Serializable data class EventItem(val startsAt: String = "", val country: String = "", val title: String = "", val importance: Int = 1, val sourceUrl: String? = null, val source: String = "")

@Serializable data class TradeEvent(val ts: String = "", val kind: String = "", val detail: String = "")

@Serializable
data class OrderRow(
    val purpose: String = "", val side: String = "", val orderType: String = "", val qty: Int = 0, val price: Double? = null,
    val triggerPrice: Double? = null, val status: String = "", val filledQty: Int = 0, val avgPrice: Double? = null,
    val brokerId: String? = null, val message: String? = null, val createdAt: String? = null,
)

@Serializable
data class Trade(
    val id: Long = 0, val createdAt: String? = null, val mode: String = "", val origin: String = "desk", val model: String = "",
    val index: String = "", val action: String = "", val symbol: String = "", val exchange: String = "", val strike: Double = 0.0,
    val expiry: String? = null, val lots: Int = 0, val lotSize: Int = 0, val qty: Int = 0, val state: String = "",
    val confidence: Double = 0.0, val entryLimit: Double = 0.0, val entryPrice: Double? = null, val stopLoss: Double = 0.0,
    val stopNow: Double? = null, val target1: Double = 0.0, val target2: Double = 0.0, val indexEntry: Double = 0.0,
    val indexStop: Double = 0.0, val indexTarget1: Double = 0.0, val indexTarget2: Double = 0.0, val riskReward: Double = 0.0,
    val filledQty: Int = 0, val openQty: Int = 0, val t1Done: Boolean = false, val ltp: Double? = null, val unrealised: Double? = null,
    val grossPnl: Double? = null, val charges: Double? = null, val netPnl: Double? = null, val exitReason: String? = null,
    val enteredAt: String? = null, val exitedAt: String? = null, val expiresAt: String? = null, val validUntil: String? = null,
    val maxHoldMin: Int = 0, val thesis: String = "", val note: String? = null, val manageNote: String? = null,
    val highPrice: Double? = null, val lowPrice: Double? = null, val exitValue: Double? = null, val scoutDecision: Long? = null,
    val deciderDecision: Long? = null,
    val events: List<TradeEvent> = emptyList(), val orders: List<OrderRow> = emptyList(), val plan: Plan? = null, val premiums: Premiums? = null,
) {
    val active: Boolean get() = state in setOf("PROPOSED", "ENTERING", "OPEN", "EXITING")
}

@Serializable
data class Dashboard(
    val serverTime: String? = null, val phase: String = "", val nextOpen: String? = null, val mode: String = "PAPER", val kite: Kite = Kite(),
    val feed: Feed = Feed(), val sentiment: Sentiment = Sentiment(), val indices: List<Card> = emptyList(),
    val global: List<GlobalRow> = emptyList(), val news: List<NewsItem> = emptyList(), val events: List<EventItem> = emptyList(),
    val bestSetup: Call? = null, val trades: List<Trade> = emptyList(), val cycle: Cycle? = null, val today: Today = Today(),
    val budget: Budget = Budget(), val alertsToday: Int = 0,
)

// ---------- index detail ----------

@Serializable data class Component(val score: Double? = null, val weight: Double = 0.0, val reason: String = "", val detail: JsonObject? = null)

@Serializable
data class TF(
    val score: Int = 0, val close: Double? = null, val ema20: Double? = null, val ema50: Double? = null, val rsi: Double? = null,
    val macd: Double? = null, val macdSignal: Double? = null, val macdHist: Double? = null, val atr: Double? = null, val adx: Double? = null,
    val bbLow: Double? = null, val bbMid: Double? = null, val bbHigh: Double? = null, val vwap: Double? = null,
    val relativeVolume: Double? = null, val structure: String = "", val barTime: Long = 0,
)

@Serializable
data class Technical(
    val score: Double = 0.0, val agreement: Double = 0.0, val trend: String = "", val strength: String = "", val adx: Double? = null,
    val regime: String = "", val reasons: List<String> = emptyList(), val timeframes: Map<String, TF> = emptyMap(),
)

@Serializable
data class Level(
    val price: Double = 0.0, val low: Double = 0.0, val high: Double = 0.0, val side: String = "", val strength: Double = 0.0,
    val touches: Int = 0, val holds: Int = 0, val volumeConfirmed: Boolean? = null, val status: String = "",
    val sources: List<String> = emptyList(), val lastTouch: String? = null,
)

@Serializable data class Zone(val kind: String = "", val low: Double = 0.0, val high: Double = 0.0, val formed: String? = null, val fresh: Boolean = false, val volumeConfirmed: Boolean? = null)

@Serializable
data class Levels(
    val atr15: Double = 0.0, val supports: List<Level> = emptyList(), val resistances: List<Level> = emptyList(),
    val immediateSupport: Level? = null, val immediateResistance: Level? = null, val majorSupport: Level? = null,
    val majorResistance: Level? = null, val demand: List<Zone> = emptyList(), val supply: List<Zone> = emptyList(),
    val refs: Map<String, Double> = emptyMap(),
)

@Serializable
data class ThirtyDay(
    val sessions: Int = 0, val from: String = "", val to: String = "", val high: Double? = null, val highDate: String = "",
    val low: Double? = null, val lowDate: String = "", val changePct: Double = 0.0, val slopePerDay: Double = 0.0, val upDays: Int = 0,
    val downDays: Int = 0, val averageRange: Double? = null, val largestUpPct: Double? = null, val largestDownPct: Double? = null,
    val volatilityAnnualPct: Double? = null, val swingHighs: List<String> = emptyList(), val swingLows: List<String> = emptyList(),
    val fibonacci: Map<String, Double> = emptyMap(), val fibonacciLeg: String = "", val closes: List<Double> = emptyList(),
    val dates: List<String> = emptyList(),
)

@Serializable data class CheckItem(val id: String = "", val label: String = "", val state: String = "", val detail: String = "")
@Serializable data class SetupView(val action: String = "", val side: String? = null, val confidence: Double = 0.0, val checklist: List<CheckItem> = emptyList(), val waitingFor: List<String> = emptyList(), val reasons: List<String> = emptyList())

@Serializable
data class Detail(
    val components: Map<String, Component> = emptyMap(), val coverage: Double? = null, val missing: List<String> = emptyList(),
    val technical: Technical? = null, val levels: Levels? = null, val thirtyDay: ThirtyDay? = null, val setup: SetupView? = null,
)

@Serializable data class PlanCheck(val name: String = "", val ok: Boolean = false, val detail: String = "")

@Serializable
data class Plan(
    val action: String = "", val confidence: Double = 0.0, val contract: String = "", val entryLow: Double = 0.0, val entryHigh: Double = 0.0,
    val stop: Double = 0.0, val target1: Double = 0.0, val target2: Double = 0.0, val validMinutes: Int = 0, val maxHoldMinutes: Int = 0,
    val thesis: String = "", val evidence: List<String> = emptyList(), val invalidation: List<String> = emptyList(), val risks: List<String> = emptyList(),
)

@Serializable
data class Premiums(
    val entryRef: Double = 0.0, val entryLimit: Double = 0.0, val stop: Double = 0.0, val target1: Double = 0.0, val target2: Double = 0.0,
    val cost: Double = 0.0, val riskReward: Double = 0.0, val riskReward2: Double = 0.0, val riskPerUnit: Double = 0.0,
    val contract: String = "", val symbol: String? = null, val strike: Double = 0.0, val side: String = "",
)

@Serializable
data class Decision(
    val id: Long = 0, val ts: String = "", val role: String = "", val model: String = "", val action: String = "", val confidence: Double = 0.0,
    val valid: Boolean = false, val outcome: String = "", val packetId: Long? = null, val thesis: String = "", val plan: Plan? = null,
    val premiums: Premiums? = null, val checks: List<PlanCheck> = emptyList(), val latencyMs: Int? = null, val costUsd: Double? = null,
    val provider: String? = null, val index: String? = null,
)

@Serializable data class Bar(val t: Long = 0, val o: Double = 0.0, val h: Double = 0.0, val l: Double = 0.0, val c: Double = 0.0, val v: Double = 0.0)
@Serializable data class Candles(val m5: List<Bar> = emptyList(), val m15: List<Bar> = emptyList(), val d1: List<Bar> = emptyList())

@Serializable data class Writing(val strike: Double = 0.0, val oi: Double = 0.0, val oiChange: Double = 0.0)

@Serializable
data class ChainSummary(
    val spot: Double? = null, val forward: Double? = null, val atm: Double? = null, val atmIv: Double? = null, val pcrOi: Double? = null,
    val pcrVolume: Double? = null, val pcrOiChange: Double? = null, val maxPain: Double? = null, val callWall: Double? = null,
    val putWall: Double? = null, val callWriting: List<Writing> = emptyList(), val putWriting: List<Writing> = emptyList(),
    val expectedMove: Double? = null, val skew: Double? = null, val breakoutStrike: Double? = null, val breakdownStrike: Double? = null,
    val score: Double? = null, val reasons: List<String> = emptyList(), val notes: List<String> = emptyList(),
)

@Serializable
data class IndexDetail(
    val card: Card = Card(), val detail: Detail? = null, val decisions: List<Decision> = emptyList(), val candles: Candles = Candles(),
    val chain: ChainSummary? = null, val news: JsonObject? = null,
)

@Serializable data class Fact(val id: String = "", val group: String = "", val text: String = "")
@Serializable data class PacketView(val id: Long = 0, val ts: String = "", val index: String = "", val facts: List<Fact> = emptyList())

// ---------- option chain ----------

@Serializable
data class Leg(
    val ltp: Double? = null, val bid: Double? = null, val ask: Double? = null, val spreadPct: Double? = null, val volume: Double? = null,
    val oi: Double? = null, val oiChange: Double? = null, val iv: Double? = null, val delta: Double? = null, val gamma: Double? = null,
    val theta: Double? = null, val vega: Double? = null, val buildup: String? = null,
)

@Serializable data class ChainRow(val strike: Double = 0.0, val ce: Leg? = null, val pe: Leg? = null)

@Serializable
data class Chain(
    val index: String = "", val expiry: String = "", val expiries: List<String> = emptyList(), val spot: Double = 0.0,
    val future: Double? = null, val lotSize: Int = 0, val source: String = "", val updatedAt: String? = null, val ageS: Double = 0.0,
    val summary: ChainSummary = ChainSummary(), val ivPercentile: Double? = null, val ivPercentileBasis: String? = null,
    val rows: List<ChainRow> = emptyList(),
)

// ---------- global ----------

@Serializable data class GlobalItem(val code: String = "", val name: String = "", val changePct: Double = 0.0, val effect: Int = 0, val weight: Double = 0.0, val correlation: Double? = null, val why: String = "")
@Serializable data class FlowRow(val day: String = "", val participant: String = "", val segment: String = "", val netCr: Double = 0.0)
@Serializable data class GlobalView(val quotes: List<GlobalRow> = emptyList(), val score: Double? = null, val reason: String = "", val items: List<GlobalItem> = emptyList(), val flows: List<FlowRow> = emptyList(), val phase: String = "")

// ---------- settings ----------

@Serializable
data class TradingConfig(
    val mode: String = "PAPER", val riskPerTrade: Double? = null, val maxDailyLoss: Double? = null, val maxLots: Int = 1,
    val maxTradesPerDay: Int = 3, val maxLossesInARow: Int = 2, val minConfidence: Double = 65.0,
    val indices: List<String> = listOf("NIFTY", "SENSEX", "BANKNIFTY"), val approvalSeconds: Int = 90,
)

@Serializable data class Models(val scout: String = "", val decider: String = "", val manage: String = "", val news: String = "", val shadows: List<String> = emptyList())
@Serializable data class AlertKind(val on: Boolean = true, val label: String = "")
@Serializable data class Strategy(val entryFrom: String = "", val entryTo: String = "", val squareOff: String = "", val minRiskReward: Double = 0.0)

@Serializable
data class SettingsView(
    val trading: TradingConfig = TradingConfig(), val models: Models = Models(), val budgetUsd: Double = 3.0,
    val alerts: Map<String, AlertKind> = emptyMap(), val kite: Kite = Kite(), val strategy: Strategy = Strategy(),
)

@Serializable
data class SettingsUpdate(
    val trading: TradingConfig? = null, val models: Models? = null, val budgetUsd: Double? = null,
    val alerts: Map<String, Boolean>? = null, val confirmLive: Boolean = false,
)

// ---------- models and performance ----------

@Serializable
data class Perf(
    val trades: Int = 0, val wins: Int = 0, val avgR: Double? = null, val totalR: Double? = null, val netPerLot: Double? = null,
    val avgMinutes: Double? = null, val worstR: Double? = null, val bestR: Double? = null,
)

@Serializable
data class ModelScore(
    val model: String = "", val calls: Int = 0, val failures: Int = 0, val avgLatencyMs: Int? = null, val costUsd: Double = 0.0,
    val costTodayUsd: Double = 0.0, val decisions: Int = 0, val tradeCalls: Int = 0, val validPlans: Int = 0, val desk: Perf? = null,
    val shadow: Perf? = null,
)

@Serializable
data class CatalogEntry(
    val id: String = "", val hosts: Int = 0, val schema: Boolean = false, val priceIn: Double = 0.0, val priceOut: Double = 0.0,
    val firstTokenMs: Double = 0.0, val tokensPerS: Double = 0.0, val context: Int = 0,
)

@Serializable data class ModelsView(val catalog: List<CatalogEntry> = emptyList(), val selected: Models? = null, val scoreboard: List<ModelScore> = emptyList(), val error: String? = null)

@Serializable data class Bucket(val trades: Int = 0, val wins: Int = 0, val net: Double = 0.0)
@Serializable data class EquityPoint(val t: String = "", val equity: Double = 0.0)

@Serializable
data class Performance(
    val trades: Int = 0, val net: Double = 0.0, val winRate: Double? = null, val avgWin: Double? = null, val avgLoss: Double? = null,
    val profitFactor: Double? = null, val maxDrawdown: Double = 0.0, val byIndex: Map<String, Bucket> = emptyMap(),
    val byHour: Map<String, Bucket> = emptyMap(), val byExit: Map<String, Bucket> = emptyMap(), val equity: List<EquityPoint> = emptyList(),
)

@Serializable data class AlertItem(val id: Long = 0, val ts: String = "", val kind: String = "", val index: String? = null, val title: String = "", val body: String = "", val data: JsonObject? = null)
@Serializable data class LoginUrl(val url: String = "")
@Serializable data class Ok(val ok: Boolean = true, val closing: Int? = null, val push: Boolean? = null)
@Serializable data class DeviceIn(val token: String)

data class LiveEvent(val type: String, val data: JsonElement)
