package com.indexdesk.app.ui.dashboard

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavController
import com.indexdesk.app.data.Call
import com.indexdesk.app.data.Card
import com.indexdesk.app.data.Dashboard
import com.indexdesk.app.data.NewsItem
import com.indexdesk.app.ui.common.Banner
import com.indexdesk.app.ui.common.ChangeText
import com.indexdesk.app.ui.common.Content
import com.indexdesk.app.ui.common.Every
import com.indexdesk.app.ui.common.KeyValue
import com.indexdesk.app.ui.common.Loader
import com.indexdesk.app.ui.common.Pill
import com.indexdesk.app.ui.common.ScoreBar
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.Stat
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.common.actionColor
import com.indexdesk.app.ui.common.actionLabel
import com.indexdesk.app.ui.common.ago
import com.indexdesk.app.ui.common.num
import com.indexdesk.app.ui.common.outlookColor
import com.indexdesk.app.ui.common.pct
import com.indexdesk.app.ui.common.rememberRunner
import com.indexdesk.app.ui.common.shortModel
import com.indexdesk.app.ui.common.signed
import com.indexdesk.app.ui.common.signedRupees
import com.indexdesk.app.ui.common.startKiteLogin
import com.indexdesk.app.ui.common.statusColor
import com.indexdesk.app.ui.common.timeIst
import com.indexdesk.app.ui.common.usd
import com.indexdesk.app.ui.common.whenIst
import com.indexdesk.app.ui.common.words
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Amber
import com.indexdesk.app.ui.theme.Down
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Numbers
import com.indexdesk.app.ui.theme.Up
import com.indexdesk.app.ui.theme.signColor
import com.indexdesk.app.ui.trades.TradeCard

@Composable
fun DashboardScreen(nav: NavController) {
    val app = LocalApp.current
    val vm: Loader<Dashboard> = viewModel(key = "dashboard") { Loader { app.api.dashboard() } }
    val state by vm.state.collectAsStateWithLifecycle()
    Every(5_000) { vm.refresh() }
    LaunchedEffect(Unit) {
        app.live.events.collect { ev ->
            if (ev.type == "analysis") {
                runCatching { app.api.json.decodeFromJsonElement(Card.serializer(), ev.data) }.getOrNull()?.let { c ->
                    vm.update { d -> d.copy(indices = d.indices.map { if (it.code == c.code) c.copy(call = c.call ?: it.call) else it }) }
                }
            }
        }
    }
    LaunchedEffect(state) { vm.data?.trades?.forEach(app::track) }
    Column {
        val d = vm.data
        TopBar(
            "Index Desk",
            subtitle = d?.let { "${words(it.phase)} · ${it.mode}${if (it.feed.flowing) " · live" else ""}" },
            actions = { IconButton(onClick = vm::refresh) { Icon(Icons.Filled.Refresh, "Refresh") } },
        )
        Content(state, vm::refresh) { DashboardBody(nav, it) }
    }
}

@Composable
private fun DashboardBody(nav: NavController, d: Dashboard) {
    val app = LocalApp.current
    val ctx = LocalContext.current
    val act = rememberRunner()
    LazyColumn(contentPadding = androidx.compose.foundation.layout.PaddingValues(bottom = 16.dp)) {
        if (!d.kite.connected) item {
            Banner("Log in to ${d.kite.broker} for today's live prices and orders.", Amber, "Connect") { act { startKiteLogin(ctx, app.api) } }
        }
        if (d.phase == "OPEN" && !d.feed.flowing) item { Banner("Live prices are not arriving. Check the ${d.kite.broker} login and the server.", Down) }
        if (d.mode == "OFF") item { Banner("Trading is switched off. The AI models are not being asked.", Muted, "Settings") { nav.navigate("settings") } }
        if (d.budget.limitUsd > 0 && d.budget.spentUsd >= 0.9 * d.budget.limitUsd) item {
            Banner("AI budget for today is almost used: ${usd(d.budget.spentUsd)} of ${usd(d.budget.limitUsd)}.", Amber, "Change") { nav.navigate("settings") }
        }
        val active = d.trades.filter { it.active && it.state != "PROPOSED" }
        items(active, key = { "t${it.id}" }) { t ->
            TradeCard(t, onOpen = { nav.navigate("trade/${t.id}") }, onExit = { act { app.api.exit(t.id) } })
        }
        item {
            Section("Market") {
                Row(Modifier.fillMaxWidth()) {
                    Stat("Sentiment", d.sentiment.label.ifBlank { "—" } + (d.sentiment.score?.let { " (${signed(it, 0)})" } ?: ""), outlookColor(d.sentiment.label), Modifier.weight(1.4f))
                    Stat("Today (${d.today.mode.lowercase()})", signedRupees(d.today.realised + d.today.unrealised), signColor(d.today.realised + d.today.unrealised), Modifier.weight(1f))
                    Stat("Trades", "${d.today.trades}", modifier = Modifier.weight(0.6f))
                }
                if (d.nextOpen != null) Text("Market opens ${whenIst(d.nextOpen)} IST", color = Muted, style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(top = 6.dp))
            }
        }
        items(d.indices, key = { it.code }) { c -> IndexCard(c) { nav.navigate("index/${c.code}") } }
        item { CycleCard(d, onOpen = { nav.navigate("ai") }) }
        if (d.global.isNotEmpty()) item {
            Section("Global markets", onClick = { nav.navigate("global") }) {
                d.global.take(8).forEach { g ->
                    Row(Modifier.fillMaxWidth().padding(vertical = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(g.name, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
                        if (g.status != "LIVE") Text(words(g.status), color = Muted, style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(end = 8.dp))
                        Text(num(g.last), style = MaterialTheme.typography.bodyMedium.merge(Numbers), modifier = Modifier.padding(end = 10.dp))
                        Text(pct(g.changePct), color = signColor(g.changePct), style = MaterialTheme.typography.bodyMedium.merge(Numbers))
                    }
                }
            }
        }
        if (d.news.isNotEmpty()) item {
            Section("News that can move the market", onClick = { nav.navigate("news") }) {
                d.news.take(5).forEach { NewsLine(it) }
            }
        }
        if (d.events.isNotEmpty()) item {
            Section("Scheduled") {
                d.events.forEach { e -> KeyValue("${e.title} (${e.country})", whenIst(e.startsAt), if (e.importance >= 3) Amber else Muted) }
            }
        }
        item {
            Text(
                "AI spend today ${usd(d.budget.spentUsd)} of ${usd(d.budget.limitUsd)} · prices from ${d.feed.provider ?: "—"}",
                color = Muted, style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
            )
        }
    }
}

@Composable
fun IndexCard(c: Card, onClick: () -> Unit) {
    Section(onClick = onClick) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(c.name, style = MaterialTheme.typography.titleMedium, modifier = Modifier.weight(1f))
            Pill(words(c.status), statusColor(c.status))
        }
        Row(verticalAlignment = Alignment.Bottom, modifier = Modifier.padding(top = 2.dp)) {
            Text(num(c.ltp), style = MaterialTheme.typography.headlineSmall.merge(Numbers), fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.width(10.dp))
            ChangeText(c.change, c.changePct)
        }
        Spacer(Modifier.height(8.dp))
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Pill(c.outlook ?: "No outlook yet", outlookColor(c.outlook))
            Text(
                listOfNotNull(c.score?.let { "score ${signed(it, 0)}" }, c.regime?.let(::words), c.confidence?.let { "confidence ${num(it, 0)}%" }).joinToString(" · "),
                color = Muted, style = MaterialTheme.typography.labelSmall, maxLines = 1, overflow = TextOverflow.Ellipsis,
            )
        }
        Spacer(Modifier.height(6.dp))
        ScoreBar(c.score)
        Spacer(Modifier.height(8.dp))
        Row(Modifier.fillMaxWidth()) {
            Stat("Support", num(c.support, 0), Up, Modifier.weight(1f))
            Stat("Resistance", num(c.resistance, 0), Down, Modifier.weight(1f))
            Stat("VWAP", num(c.vwap, 0), modifier = Modifier.weight(1f))
        }
        c.call?.let { CallLine(it) }
    }
}

@Composable
fun CallLine(k: Call) {
    Row(Modifier.padding(top = 8.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Text("AI ${timeIst(k.at)}", color = Muted, style = MaterialTheme.typography.labelSmall)
        Pill(actionLabel(k.action), actionColor(k.action))
        if (k.action != "NO_TRADE") Text("${num(k.confidence, 0)}%", style = MaterialTheme.typography.labelSmall.merge(Numbers))
        Text(k.outcome, color = Muted, style = MaterialTheme.typography.labelSmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun CycleCard(d: Dashboard, onOpen: () -> Unit) {
    val c = d.cycle ?: return
    Section("Last AI check ${timeIst(c.at)}", onClick = onOpen) {
        c.note?.let { Text(it, color = Muted, style = MaterialTheme.typography.bodySmall) }
        c.notes?.forEach { (index, note) -> KeyValue(index, note.take(60)) }
        d.bestSetup?.let { b ->
            Spacer(Modifier.height(6.dp))
            Text(
                "Best idea: ${actionLabel(b.action)} ${b.contract ?: ""} · ${num(b.confidence, 0)}% · ${shortModel(b.model)}",
                color = actionColor(b.action), style = MaterialTheme.typography.bodySmall,
            )
        }
    }
}

@Composable
private fun NewsLine(n: NewsItem) {
    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.Top) {
        Pill(signed(n.impact.toDouble(), 0), signColor(n.impact.toDouble()))
        Spacer(Modifier.width(8.dp))
        Column(Modifier.weight(1f)) {
            Text(n.headline, style = MaterialTheme.typography.bodyMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
            Text("${n.source} · ${ago(n.publishedAt)} · ${words(n.verification)}", color = Muted, style = MaterialTheme.typography.labelSmall)
        }
    }
}

