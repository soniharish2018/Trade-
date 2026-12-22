package com.indexdesk.app.ui.outlook

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavController
import com.indexdesk.app.data.GlobalView
import com.indexdesk.app.ui.common.Content
import com.indexdesk.app.ui.common.Every
import com.indexdesk.app.ui.common.KeyValue
import com.indexdesk.app.ui.common.Loader
import com.indexdesk.app.ui.common.ScoreRow
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.common.crore
import com.indexdesk.app.ui.common.dayMonth
import com.indexdesk.app.ui.common.num
import com.indexdesk.app.ui.common.pct
import com.indexdesk.app.ui.common.signed
import com.indexdesk.app.ui.common.words
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Numbers
import com.indexdesk.app.ui.theme.signColor

@Composable
fun GlobalScreen(nav: NavController) {
    val app = LocalApp.current
    val vm: Loader<GlobalView> = viewModel(key = "global") { Loader { app.api.global() } }
    val state by vm.state.collectAsStateWithLifecycle()
    Every(30_000) { vm.refresh() }
    Column {
        TopBar("Global markets and flows", nav)
        Content(state, vm::refresh) { g ->
            LazyColumn(contentPadding = PaddingValues(bottom = 20.dp)) {
                item {
                    Section("Effect on Indian indices") {
                        ScoreRow("Overseas cues", g.score, g.reason)
                        g.items.forEach { i ->
                            Row(Modifier.fillMaxWidth().padding(vertical = 3.dp), verticalAlignment = Alignment.CenterVertically) {
                                Column(Modifier.weight(1f)) {
                                    Text("${i.name} ${pct(i.changePct)}", style = MaterialTheme.typography.bodyMedium)
                                    Text(i.why + (i.correlation?.let { " · measured correlation ${num(it)}" } ?: ""), color = Muted, style = MaterialTheme.typography.labelSmall)
                                }
                                Text(signed(i.effect.toDouble(), 0), color = signColor(i.effect.toDouble()), style = MaterialTheme.typography.bodyMedium.merge(Numbers))
                            }
                        }
                    }
                }
                g.quotes.groupBy { it.group }.forEach { (group, rows) ->
                    item {
                        Section(words(group)) {
                            rows.forEach { q ->
                                Row(Modifier.fillMaxWidth().padding(vertical = 3.dp), verticalAlignment = Alignment.CenterVertically) {
                                    Column(Modifier.weight(1f)) {
                                        Text(q.name, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                        Text("${words(q.status)} · ${q.source}", color = Muted, style = MaterialTheme.typography.labelSmall)
                                    }
                                    Text(num(q.last), style = MaterialTheme.typography.bodyMedium.merge(Numbers), modifier = Modifier.padding(end = 12.dp))
                                    Text(pct(q.changePct), color = signColor(q.changePct), style = MaterialTheme.typography.bodyMedium.merge(Numbers))
                                }
                            }
                        }
                    }
                }
                if (g.flows.isNotEmpty()) item {
                    Section("FII / DII (₹ crore, net)") {
                        g.flows.groupBy { it.day }.toSortedMap(compareByDescending { it }).entries.take(10).forEach { (day, rows) ->
                            val fii = rows.filter { it.participant == "FII" && it.segment == "CASH" }.sumOf { it.netCr }
                            val dii = rows.filter { it.participant == "DII" && it.segment == "CASH" }.sumOf { it.netCr }
                            KeyValue(dayMonth(day), "FII ${crore(fii)}   DII ${crore(dii)}", signColor(fii + dii))
                        }
                    }
                }
            }
        }
    }
}
