package com.indexdesk.app.ui.index

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.GridOn
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavController
import com.indexdesk.app.data.Card
import com.indexdesk.app.data.Detail
import com.indexdesk.app.data.IndexDetail
import com.indexdesk.app.data.Level
import com.indexdesk.app.ui.common.Bullets
import com.indexdesk.app.ui.common.CandleChart
import com.indexdesk.app.ui.common.ChangeText
import com.indexdesk.app.ui.common.Content
import com.indexdesk.app.ui.common.Every
import com.indexdesk.app.ui.common.HLine
import com.indexdesk.app.ui.common.KeyValue
import com.indexdesk.app.ui.common.Loader
import com.indexdesk.app.ui.common.Pill
import com.indexdesk.app.ui.common.ScoreBar
import com.indexdesk.app.ui.common.ScoreRow
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.Sparkline
import com.indexdesk.app.ui.common.Stat
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.common.dayMonth
import com.indexdesk.app.ui.common.num
import com.indexdesk.app.ui.common.outlookColor
import com.indexdesk.app.ui.common.pct
import com.indexdesk.app.ui.common.signed
import com.indexdesk.app.ui.common.statusColor
import com.indexdesk.app.ui.common.timeSecIst
import com.indexdesk.app.ui.common.words
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Amber
import com.indexdesk.app.ui.theme.Down
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Numbers
import com.indexdesk.app.ui.theme.Up
import com.indexdesk.app.ui.theme.signColor

private val COMPONENTS = listOf("technical" to "Price action", "options" to "Option chain", "news" to "News", "global" to "Overseas markets", "institutional" to "FII / DII flows")

@Composable
fun IndexScreen(nav: NavController, code: String) {
    val app = LocalApp.current
    val vm: Loader<IndexDetail> = viewModel(key = "index-$code") { Loader { app.api.index(code) } }
    val state by vm.state.collectAsStateWithLifecycle()
    Every(15_000) { vm.refresh() }
    LaunchedEffect(code) {
        app.live.events.collect { ev ->
            if (ev.type == "analysis") {
                runCatching { app.api.json.decodeFromJsonElement(Card.serializer(), ev.data) }.getOrNull()
                    ?.takeIf { it.code == code }
                    ?.let { c -> vm.update { d -> d.copy(card = c.copy(call = c.call ?: d.card.call)) } }
            }
        }
    }
    Column {
        val c = vm.data?.card
        TopBar(
            c?.name ?: code, nav, subtitle = c?.let { "${words(it.status)} · ${timeSecIst(it.updatedAt)} IST" },
            actions = {
                IconButton(onClick = { nav.navigate("chain/$code") }) { Icon(Icons.Filled.GridOn, "Option chain") }
                IconButton(onClick = vm::refresh) { Icon(Icons.Filled.Refresh, "Refresh") }
            },
        )
        Content(state, vm::refresh) { IndexBody(nav, code, it) }
    }
}

@Composable
private fun IndexBody(nav: NavController, code: String, x: IndexDetail) {
    val c = x.card
    val d = x.detail
    var tf by rememberSaveable { mutableStateOf("5m") }
    LazyColumn(contentPadding = PaddingValues(bottom = 20.dp)) {
        item {
            Section {
                Row(verticalAlignment = Alignment.Bottom) {
                    Text(num(c.ltp), style = MaterialTheme.typography.headlineMedium.merge(Numbers), fontWeight = FontWeight.SemiBold)
                    Spacer(Modifier.width(10.dp))
                    ChangeText(c.change, c.changePct, big = true)
                }
                Row(Modifier.fillMaxWidth().padding(top = 8.dp)) {
                    Stat("Open", num(c.open, 1), modifier = Modifier.weight(1f))
                    Stat("High", num(c.high, 1), modifier = Modifier.weight(1f))
                    Stat("Low", num(c.low, 1), modifier = Modifier.weight(1f))
                    Stat("Prev close", num(c.prevClose, 1), modifier = Modifier.weight(1f))
                }
                Row(Modifier.padding(top = 10.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Pill(c.outlook ?: "No outlook", outlookColor(c.outlook))
                    Pill(words(c.status), statusColor(c.status))
                    Text(
                        listOfNotNull(c.trend?.let { "${words(it)} ${c.strength ?: ""}".trim() }, c.confidence?.let { "confidence ${num(it, 0)}%" }).joinToString(" · "),
                        color = Muted, style = MaterialTheme.typography.labelSmall,
                    )
                }
                Spacer(Modifier.height(6.dp))
                ScoreBar(c.score)
            }
        }
        item {
            Section(trailing = {
                listOf("5m", "15m", "1D").forEach { k ->
                    FilterChip(selected = tf == k, onClick = { tf = k }, label = { Text(k) }, modifier = Modifier.padding(start = 6.dp))
                }
            }) {
                val bars = when (tf) { "15m" -> x.candles.m15; "1D" -> x.candles.d1; else -> x.candles.m5 }.takeLast(if (tf == "1D") 60 else 75)
                val lv = d?.levels
                val lines = buildList {
                    lv?.immediateSupport?.let { add(HLine(it.price, Up, "S")) }
                    lv?.immediateResistance?.let { add(HLine(it.price, Down, "R")) }
                    lv?.majorSupport?.takeIf { it.price != lv?.immediateSupport?.price }?.let { add(HLine(it.price, Up.copy(alpha = 0.6f), "S2")) }
                    lv?.majorResistance?.takeIf { it.price != lv?.immediateResistance?.price }?.let { add(HLine(it.price, Down.copy(alpha = 0.6f), "R2")) }
                    if (tf != "1D") c.vwap?.let { add(HLine(it, Amber, "VWAP")) }
                }
                CandleChart(bars, lines, daily = tf == "1D")
            }
        }
        item {
            Section("AI decisions", trailing = { Text("All", color = MaterialTheme.colorScheme.primary, modifier = Modifier.padding(4.dp)) }, onClick = { nav.navigate("ai") }) {
                if (x.decisions.isEmpty()) Text("No decisions yet today. Models are asked every five minutes while trading is on.", color = Muted, style = MaterialTheme.typography.bodySmall)
            }
        }
        items(x.decisions.take(6), key = { "d${it.id}" }) { dec -> DecisionCard(dec) { id -> nav.navigate("packet/$id") } }
        if (d != null) {
            item { Breakdown(d) }
            d.technical?.let { t ->
                item {
                    Section("Price action: ${words(t.regime)}") {
                        Bullets(t.reasons)
                        Spacer(Modifier.height(8.dp))
                        Row(Modifier.fillMaxWidth()) {
                            listOf("", "Score", "RSI", "ADX", "Swings").forEachIndexed { i, h ->
                                Text(h, color = Muted, style = MaterialTheme.typography.labelSmall, modifier = Modifier.weight(if (i == 4) 1.6f else 1f))
                            }
                        }
                        t.timeframes.forEach { (name, f) ->
                            Row(Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
                                Text(name, modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
                                Text(signed(f.score.toDouble(), 0), color = signColor(f.score.toDouble()), modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodySmall.merge(Numbers))
                                Text(num(f.rsi, 0), modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodySmall.merge(Numbers))
                                Text(num(f.adx, 0), modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodySmall.merge(Numbers))
                                Text(f.structure, modifier = Modifier.weight(1.6f), style = MaterialTheme.typography.bodySmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            }
                        }
                    }
                }
            }
            d.levels?.let { lv ->
                item {
                    Section("Support and resistance") {
                        Text("15-minute ATR ${num(lv.atr15, 1)} points", color = Muted, style = MaterialTheme.typography.labelSmall)
                        lv.resistances.take(4).reversed().forEach { LevelRow(it, c.ltp) }
                        Text("— ${num(c.ltp, 1)} —", color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.labelMedium.merge(Numbers), modifier = Modifier.padding(vertical = 4.dp))
                        lv.supports.take(4).forEach { LevelRow(it, c.ltp) }
                        (lv.demand + lv.supply).forEach { z ->
                            KeyValue("${words(z.kind)} zone${if (z.fresh) " (untested)" else ""}", "${num(z.low, 0)} – ${num(z.high, 0)}", if (z.kind == "DEMAND") Up else Down)
                        }
                    }
                }
            }
            x.chain?.let { ch ->
                item {
                    Section("Option chain", onClick = { nav.navigate("chain/$code") }) {
                        Row(Modifier.fillMaxWidth()) {
                            Stat("PCR (OI)", num(ch.pcrOi), modifier = Modifier.weight(1f))
                            Stat("Max pain", num(ch.maxPain, 0), modifier = Modifier.weight(1f))
                            Stat("ATM IV", ch.atmIv?.let { num(it, 1) + "%" } ?: "—", modifier = Modifier.weight(1f))
                        }
                        Row(Modifier.fillMaxWidth().padding(top = 6.dp)) {
                            Stat("Put wall", num(ch.putWall, 0), Up, Modifier.weight(1f))
                            Stat("Call wall", num(ch.callWall, 0), Down, Modifier.weight(1f))
                            Stat("Expected move", ch.expectedMove?.let { "±" + num(it, 0) } ?: "—", modifier = Modifier.weight(1f))
                        }
                        Spacer(Modifier.height(6.dp))
                        Bullets(ch.reasons.take(3) + ch.notes)
                    }
                }
            }
            d.setup?.let { s ->
                item {
                    Section("Rule-based breakout screen: ${words(s.action)}") {
                        s.checklist.forEach { k ->
                            val col = when (k.state) { "PASS" -> Up; "FAIL" -> Down; else -> Muted }
                            Row(Modifier.padding(vertical = 2.dp)) {
                                Text(when (k.state) { "PASS" -> "✓"; "FAIL" -> "✗"; else -> "·" }, color = col, modifier = Modifier.width(18.dp))
                                Column {
                                    Text(k.label, style = MaterialTheme.typography.bodySmall)
                                    Text(k.detail, color = Muted, style = MaterialTheme.typography.labelSmall)
                                }
                            }
                        }
                        Text("The models see this screen as one input among many; it does not trade on its own.", color = Muted, style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(top = 6.dp))
                    }
                }
            }
            d.thirtyDay?.let { t ->
                item {
                    Section("Last ${t.sessions} sessions") {
                        Sparkline(t.closes, signColor(t.changePct))
                        Spacer(Modifier.height(8.dp))
                        KeyValue("Change", pct(t.changePct), signColor(t.changePct))
                        KeyValue("High", "${num(t.high, 1)} (${dayMonth(t.highDate)})")
                        KeyValue("Low", "${num(t.low, 1)} (${dayMonth(t.lowDate)})")
                        KeyValue("Up / down days", "${t.upDays} / ${t.downDays}")
                        KeyValue("Average daily range", num(t.averageRange, 0) + " pts")
                        KeyValue("Volatility (annualised)", t.volatilityAnnualPct?.let { num(it, 1) + "%" } ?: "—")
                        if (t.swingHighs.isNotEmpty()) KeyValue("Swing highs", t.swingHighs.takeLast(3).joinToString("  "))
                        if (t.swingLows.isNotEmpty()) KeyValue("Swing lows", t.swingLows.takeLast(3).joinToString("  "))
                        if (t.fibonacci.isNotEmpty()) {
                            Text("Fibonacci retracements of the ${t.fibonacciLeg} leg", color = Muted, style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(top = 6.dp))
                            t.fibonacci.forEach { (k, v) -> KeyValue(k, num(v, 1)) }
                        }
                    }
                }
            }
        }
        item {
            Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                OutlinedButton(onClick = { nav.navigate("chain/$code") }, modifier = Modifier.weight(1f)) { Text("Option chain") }
                OutlinedButton(onClick = { nav.navigate("news?index=$code") }, modifier = Modifier.weight(1f)) { Text("News") }
            }
        }
    }
}

@Composable
private fun Breakdown(d: Detail) {
    Section("What the score is made of") {
        COMPONENTS.forEach { (k, label) ->
            val comp = d.components[k]
            ScoreRow("$label${comp?.let { " · weight ${num(it.weight * 100, 0)}%" } ?: ""}", comp?.score, comp?.reason)
        }
        if (d.missing.isNotEmpty()) Text("Missing: ${d.missing.joinToString()}. Confidence is lowered.", color = Amber, style = MaterialTheme.typography.labelSmall)
    }
}

@Composable
private fun LevelRow(l: Level, ltp: Double?) {
    val col = if (l.side == "SUPPORT") Up else Down
    Row(Modifier.fillMaxWidth().padding(vertical = 3.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(num(l.price, 1), color = col, style = MaterialTheme.typography.bodyMedium.merge(Numbers), modifier = Modifier.width(78.dp))
        Column(Modifier.weight(1f)) {
            Text(
                "${l.touches} touches · ${words(l.status)}${if (l.volumeConfirmed == true) " · volume" else ""}",
                style = MaterialTheme.typography.bodySmall,
            )
            Text(l.sources.take(3).joinToString(", "), color = Muted, style = MaterialTheme.typography.labelSmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Column(horizontalAlignment = Alignment.End) {
            Text("${num(l.strength, 0)}/100", style = MaterialTheme.typography.labelMedium.merge(Numbers))
            ltp?.let { Text(signed(l.price - it, 0), color = Muted, style = MaterialTheme.typography.labelSmall.merge(Numbers)) }
        }
    }
}
