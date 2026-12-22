package com.indexdesk.app.ui.performance

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavController
import com.indexdesk.app.data.Bucket
import com.indexdesk.app.data.ModelScore
import com.indexdesk.app.data.ModelsView
import com.indexdesk.app.data.Performance
import com.indexdesk.app.data.Perf
import com.indexdesk.app.ui.common.Content
import com.indexdesk.app.ui.common.Empty
import com.indexdesk.app.ui.common.KeyValue
import com.indexdesk.app.ui.common.Loader
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.Sparkline
import com.indexdesk.app.ui.common.Stat
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.common.num
import com.indexdesk.app.ui.common.rupees
import com.indexdesk.app.ui.common.shortModel
import com.indexdesk.app.ui.common.signed
import com.indexdesk.app.ui.common.signedRupees
import com.indexdesk.app.ui.common.usd
import com.indexdesk.app.ui.common.words
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Amber
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Up
import com.indexdesk.app.ui.theme.signColor

data class PerfScreenData(val perf: Performance, val models: ModelsView)

@Composable
fun PerformanceScreen(nav: NavController) {
    val app = LocalApp.current
    val vm: Loader<PerfScreenData> = viewModel(key = "performance") { Loader { PerfScreenData(app.api.performance(), app.api.models()) } }
    val state by vm.state.collectAsStateWithLifecycle()
    Column {
        TopBar("Performance and models", nav, subtitle = "Last 30 days")
        Content(state, vm::refresh) { (p, m) ->
            LazyColumn(contentPadding = PaddingValues(bottom = 20.dp)) {
                item { Summary(p) }
                if (p.trades > 0) {
                    item { Buckets("By index", p.byIndex) }
                    item { Buckets("By hour of entry", p.byHour.toSortedMap()) }
                    item { Buckets("By way out", p.byExit.mapKeys { words(it.key) }) }
                }
                item {
                    Text(
                        "Model scoreboard. Every plan that passed the checks was also traded on paper for the model that made it, with the same rules. " +
                            "R is profit in units of the risk taken: +1 R means it made what it risked. A few weeks of results are needed before the numbers mean much.",
                        color = Muted, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
                    )
                }
                if (m.scoreboard.isEmpty()) item { Empty("No model activity yet.") }
                items(m.scoreboard, key = { it.model }) { ModelCard(it) }
            }
        }
    }
}

@Composable
private fun Summary(p: Performance) {
    Section("Your trades") {
        if (p.trades == 0) { Text("No closed trades yet.", color = Muted); return@Section }
        Row(Modifier.fillMaxWidth()) {
            Stat("Net P&L", signedRupees(p.net), signColor(p.net), Modifier.weight(1.3f))
            Stat("Trades", "${p.trades}", modifier = Modifier.weight(0.8f))
            Stat("Won", p.winRate?.let { num(it, 0) + "%" } ?: "—", modifier = Modifier.weight(0.8f))
        }
        Row(Modifier.fillMaxWidth().padding(top = 6.dp)) {
            Stat("Avg win", rupees(p.avgWin), Up, Modifier.weight(1f))
            Stat("Avg loss", rupees(p.avgLoss), signColor(p.avgLoss), Modifier.weight(1f))
            Stat("Profit factor", num(p.profitFactor), modifier = Modifier.weight(1f))
        }
        KeyValue("Largest drop from a peak", rupees(p.maxDrawdown), signColor(p.maxDrawdown))
        Spacer(Modifier.height(8.dp))
        Sparkline(p.equity.map { it.equity }, signColor(p.net), zeroLine = true)
    }
}

@Composable
private fun Buckets(title: String, map: Map<String, Bucket>) {
    Section(title) {
        map.forEach { (k, b) -> KeyValue("$k · ${b.trades} trades, ${b.wins} won", signedRupees(b.net), signColor(b.net)) }
    }
}

@Composable
private fun ModelCard(s: ModelScore) {
    Section(shortModel(s.model)) {
        Text(s.model, color = Muted, style = MaterialTheme.typography.labelSmall)
        Row(Modifier.fillMaxWidth().padding(top = 6.dp)) {
            Stat("Calls", "${s.calls}", modifier = Modifier.weight(1f))
            Stat("Failed", "${s.failures}", if (s.failures > 0) Amber else Muted, Modifier.weight(1f))
            Stat("Speed", s.avgLatencyMs?.let { num(it / 1000.0, 1) + "s" } ?: "—", modifier = Modifier.weight(1f))
            Stat("Cost", usd(s.costUsd), modifier = Modifier.weight(1f))
        }
        KeyValue("Trade ideas / passed checks", "${s.tradeCalls} / ${s.validPlans}")
        s.shadow?.let { PerfLines("On paper", it) }
        s.desk?.let { PerfLines("As the decider", it) }
    }
}

@Composable
private fun PerfLines(label: String, p: Perf) {
    KeyValue("$label: trades, won", "${p.trades}, ${p.wins}")
    KeyValue("$label: total / average R", "${signed(p.totalR)} / ${signed(p.avgR)}", signColor(p.totalR))
    p.netPerLot?.let { KeyValue("$label: net per lot", signedRupees(it), signColor(it)) }
}
