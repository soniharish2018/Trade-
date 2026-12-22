package com.indexdesk.app.ui.trades

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavController
import com.indexdesk.app.data.Trade
import com.indexdesk.app.ui.common.Content
import com.indexdesk.app.ui.common.Every
import com.indexdesk.app.ui.common.KeyValue
import com.indexdesk.app.ui.common.Loader
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.common.num
import com.indexdesk.app.ui.common.rememberRunner
import com.indexdesk.app.ui.common.rupees
import com.indexdesk.app.ui.common.shortModel
import com.indexdesk.app.ui.common.signedRupees
import com.indexdesk.app.ui.common.timeSecIst
import com.indexdesk.app.ui.common.whenIst
import com.indexdesk.app.ui.common.words
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Down
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Numbers
import com.indexdesk.app.ui.theme.Up
import com.indexdesk.app.ui.theme.signColor

@Composable
fun TradeScreen(nav: NavController, id: Long) {
    val app = LocalApp.current
    val act = rememberRunner()
    val vm: Loader<Trade> = viewModel(key = "trade-$id") { Loader { app.api.trade(id) } }
    val state by vm.state.collectAsStateWithLifecycle()
    Every(4_000) { if (vm.data?.active != false) vm.refresh() }
    Column {
        TopBar(vm.data?.symbol ?: "Trade", nav, subtitle = vm.data?.let { "${it.mode} · ${words(it.state)} · ${shortModel(it.model)}" })
        Content(state, vm::refresh) { t ->
            LazyColumn(contentPadding = PaddingValues(bottom = 20.dp)) {
                item {
                    TradeCard(
                        t, onOpen = {},
                        onExit = if (t.origin == "desk") ({ act { app.api.exit(t.id); vm.refresh() } }) else null,
                        onApprove = { act { app.api.approve(t.id); app.forget(t.id); vm.refresh() } },
                        onReject = { act { app.api.reject(t.id); app.forget(t.id); vm.refresh() } },
                    )
                }
                if (t.thesis.isNotBlank()) item { Section("Why") { Text(t.thesis, style = MaterialTheme.typography.bodyMedium) } }
                item {
                    Section("Plan in index points") {
                        KeyValue("Entry", num(t.indexEntry, 1))
                        KeyValue("Stop", num(t.indexStop, 1), Down)
                        KeyValue("Targets", "${num(t.indexTarget1, 1)} / ${num(t.indexTarget2, 1)}", Up)
                        KeyValue("Give up after", "${t.maxHoldMin} min")
                        KeyValue("Confidence", "${num(t.confidence, 0)}%")
                    }
                }
                item {
                    Section("Plan in option prices") {
                        KeyValue("Pay at most", "₹" + num(t.entryLimit))
                        KeyValue("Stop-loss now", "₹" + num(t.stopNow ?: t.stopLoss), Down)
                        KeyValue("Targets", "₹${num(t.target1)} / ₹${num(t.target2)}", Up)
                        KeyValue("Reward to risk", num(t.riskReward))
                        KeyValue("Quantity", "${t.lots} lot(s) × ${t.lotSize} = ${t.qty}")
                        t.highPrice?.let { KeyValue("Highest / lowest seen", "₹${num(it)} / ₹${num(t.lowPrice)}") }
                    }
                }
                if (t.netPnl != null) item {
                    Section("Result") {
                        KeyValue("Gross", signedRupees(t.grossPnl), signColor(t.grossPnl))
                        KeyValue("Charges (brokerage, STT, exchange, SEBI, stamp, GST)", rupees(t.charges))
                        KeyValue("Net", signedRupees(t.netPnl), signColor(t.netPnl))
                        KeyValue("Exit", words(t.exitReason))
                    }
                }
                if (!t.manageNote.isNullOrBlank()) item { Section("Latest review by the model") { Text(t.manageNote, style = MaterialTheme.typography.bodySmall) } }
                if (t.events.isNotEmpty()) item {
                    Section("What happened") {
                        t.events.forEach { e ->
                            Row(Modifier.fillMaxWidth().padding(vertical = 3.dp)) {
                                Text(timeSecIst(e.ts), color = Muted, style = MaterialTheme.typography.labelSmall.merge(Numbers), modifier = Modifier.width(64.dp))
                                Column(Modifier.weight(1f)) {
                                    Text(words(e.kind), style = MaterialTheme.typography.labelMedium)
                                    if (e.detail.isNotBlank()) Text(e.detail, color = Muted, style = MaterialTheme.typography.bodySmall)
                                }
                            }
                        }
                    }
                }
                if (t.orders.isNotEmpty()) item {
                    Section("Orders ${if (t.mode == "LIVE") "at Zerodha" else "(paper)"}") {
                        t.orders.forEach { o ->
                            Column(Modifier.padding(vertical = 4.dp)) {
                                Text(
                                    "${words(o.purpose)}: ${o.side} ${o.qty} ${o.orderType}" +
                                        (o.triggerPrice?.takeIf { it > 0 }?.let { " trigger ₹${num(it)}" } ?: "") +
                                        (o.price?.takeIf { it > 0 }?.let { " limit ₹${num(it)}" } ?: ""),
                                    style = MaterialTheme.typography.bodySmall,
                                )
                                Text(
                                    "${words(o.status)} · filled ${o.filledQty}" + (o.avgPrice?.let { " @ ₹${num(it)}" } ?: "") +
                                        (o.brokerId?.let { " · #$it" } ?: "") + (o.message?.takeIf { it.isNotBlank() }?.let { " · $it" } ?: "") +
                                        " · ${whenIst(o.createdAt)}",
                                    color = Muted, style = MaterialTheme.typography.labelSmall,
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}
