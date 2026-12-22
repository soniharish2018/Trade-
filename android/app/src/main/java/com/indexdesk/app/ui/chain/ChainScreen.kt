package com.indexdesk.app.ui.chain

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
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
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavController
import com.indexdesk.app.data.Chain
import com.indexdesk.app.data.ChainRow
import com.indexdesk.app.data.Leg
import com.indexdesk.app.ui.common.Bullets
import com.indexdesk.app.ui.common.Content
import com.indexdesk.app.ui.common.KeyValue
import com.indexdesk.app.ui.common.Loader
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.Stat
import com.indexdesk.app.ui.common.TopBar
import com.indexdesk.app.ui.common.dayMonth
import com.indexdesk.app.ui.common.num
import com.indexdesk.app.ui.common.signed
import com.indexdesk.app.ui.common.timeSecIst
import com.indexdesk.app.ui.common.words
import com.indexdesk.app.ui.nav.LocalApp
import com.indexdesk.app.ui.theme.Down
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Panel
import com.indexdesk.app.ui.theme.Up
import com.indexdesk.app.ui.theme.signColor
import kotlin.math.abs

private fun lakh(x: Double?): String = if (x == null) "—" else if (abs(x) >= 1e5) num(x / 1e5, 1) + "L" else num(x, 0)

@Composable
fun ChainScreen(nav: NavController, code: String) {
    val app = LocalApp.current
    var expiry by rememberSaveable { mutableStateOf<String?>(null) }
    val vm: Loader<Chain> = viewModel(key = "chain-$code-$expiry") { Loader { app.api.chain(code, expiry) } }
    val state by vm.state.collectAsStateWithLifecycle()
    DisposableEffect(code) {
        app.live.watchChain(code)
        onDispose { app.live.watchChain(null) }
    }
    LaunchedEffect(code, expiry) {
        app.live.events.collect { ev ->
            if (ev.type.startsWith("chain:$code")) {
                runCatching { app.api.json.decodeFromJsonElement(Chain.serializer(), ev.data) }.getOrNull()?.let { fresh ->
                    vm.update { old -> if (fresh.expiry == old.expiry) fresh else old }
                }
            }
        }
    }
    Column {
        val ch = vm.data
        TopBar(
            "$code options", nav, subtitle = ch?.let { "Expiry ${dayMonth(it.expiry)} · lot ${it.lotSize} · ${timeSecIst(it.updatedAt)}" },
            actions = { IconButton(onClick = vm::refresh) { Icon(Icons.Filled.Refresh, "Refresh") } },
        )
        Content(state, vm::refresh) { c -> ChainBody(c, onExpiry = { expiry = it }) }
    }
}

@Composable
private fun ChainBody(c: Chain, onExpiry: (String) -> Unit) {
    var picked by remember { mutableStateOf<ChainRow?>(null) }
    val s = c.summary
    val atm = s.atm
    val list = rememberLazyListState()
    LaunchedEffect(c.expiry) {
        val i = c.rows.indexOfFirst { it.strike == atm }
        if (i > 4) list.scrollToItem(i + 1 - 4)
    }
    LazyColumn(state = list) {
        item {
            Row(Modifier.horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                c.expiries.forEach { e -> FilterChip(selected = e == c.expiry, onClick = { onExpiry(e) }, label = { Text(dayMonth(e)) }) }
            }
        }
        item {
            Section {
                Row(Modifier.fillMaxWidth()) {
                    Stat("Spot", num(c.spot, 1), modifier = Modifier.weight(1f))
                    Stat("Future", num(c.future, 1), modifier = Modifier.weight(1f))
                    Stat("ATM IV", s.atmIv?.let { num(it, 1) + "%" } ?: "—", modifier = Modifier.weight(1f))
                    Stat("IV rank", c.ivPercentile?.let { num(it, 0) } ?: "—", modifier = Modifier.weight(0.8f))
                }
                Row(Modifier.fillMaxWidth().padding(top = 6.dp)) {
                    Stat("PCR OI", num(s.pcrOi), modifier = Modifier.weight(1f))
                    Stat("PCR vol", num(s.pcrVolume), modifier = Modifier.weight(1f))
                    Stat("Max pain", num(s.maxPain, 0), modifier = Modifier.weight(1f))
                    Stat("Move ±", num(s.expectedMove, 0), modifier = Modifier.weight(0.8f))
                }
                Row(Modifier.fillMaxWidth().padding(top = 6.dp)) {
                    Stat("Put wall", num(s.putWall, 0), Up, Modifier.weight(1f))
                    Stat("Call wall", num(s.callWall, 0), Down, Modifier.weight(1f))
                    Stat("Positioning", s.score?.let { signed(it, 0) } ?: "—", signColor(s.score), Modifier.weight(1.8f))
                }
                Spacer(Modifier.height(6.dp))
                Bullets(s.reasons + s.notes)
            }
        }
        item { Header() }
        items(c.rows, key = { it.strike }) { r -> StrikeRow(r, c.spot, r.strike == atm) { picked = r } }
        item { Text("Tap a strike for Greeks. OI in lakh; change since yesterday.", color = Muted, style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(16.dp)) }
    }
    picked?.let { r -> LegsDialog(r, c.lotSize) { picked = null } }
}

private val cell = TextStyle(fontSize = 12.sp, fontFeatureSettings = "tnum", textAlign = TextAlign.End)

@Composable
private fun Header() {
    Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp)) {
        listOf("OI", "Chg", "Call") .forEach { Text(it, style = cell, color = Muted, modifier = Modifier.weight(1f)) }
        Text("Strike", style = cell.copy(textAlign = TextAlign.Center), color = Muted, modifier = Modifier.weight(1.2f))
        listOf("Put", "Chg", "OI").forEach { Text(it, style = cell, color = Muted, modifier = Modifier.weight(1f)) }
    }
}

@Composable
private fun StrikeRow(r: ChainRow, spot: Double, atm: Boolean, onClick: () -> Unit) {
    val itmCall = r.strike < spot
    val shade = Panel
    Row(
        Modifier.fillMaxWidth().clickable(onClick = onClick).background(if (atm) MaterialTheme.colorScheme.primary.copy(alpha = 0.12f) else Color.Transparent)
            .padding(horizontal = 12.dp, vertical = 5.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        val ce = r.ce
        val pe = r.pe
        Row(Modifier.weight(3f).background(if (itmCall) shade else Color.Transparent)) {
            Text(lakh(ce?.oi), style = cell, modifier = Modifier.weight(1f))
            Text(lakh(ce?.oiChange), style = cell, color = signColor(ce?.oiChange), modifier = Modifier.weight(1f))
            Text(num(ce?.ltp), style = cell.copy(fontWeight = FontWeight.SemiBold), modifier = Modifier.weight(1f))
        }
        Text(num(r.strike, 0), style = cell.copy(textAlign = TextAlign.Center, fontWeight = FontWeight.SemiBold), modifier = Modifier.weight(1.2f))
        Row(Modifier.weight(3f).background(if (!itmCall) shade else Color.Transparent)) {
            Text(num(pe?.ltp), style = cell.copy(fontWeight = FontWeight.SemiBold), modifier = Modifier.weight(1f))
            Text(lakh(pe?.oiChange), style = cell, color = signColor(pe?.oiChange), modifier = Modifier.weight(1f))
            Text(lakh(pe?.oi), style = cell, modifier = Modifier.weight(1f))
        }
    }
}

@Composable
private fun LegsDialog(r: ChainRow, lot: Int, onDismiss: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        confirmButton = { TextButton(onClick = onDismiss) { Text("Close") } },
        title = { Text("Strike ${num(r.strike, 0)}") },
        text = {
            Row {
                listOf("Call" to r.ce, "Put" to r.pe).forEach { (name, leg) ->
                    Column(Modifier.weight(1f).padding(end = 8.dp)) {
                        Text(name, style = MaterialTheme.typography.titleSmall)
                        LegLines(leg, lot)
                    }
                }
            }
        },
    )
}

@Composable
private fun LegLines(l: Leg?, lot: Int) {
    if (l == null) { Text("—"); return }
    KeyValue("Last", num(l.ltp))
    KeyValue("Bid / offer", "${num(l.bid)} / ${num(l.ask)}")
    KeyValue("Spread", l.spreadPct?.let { num(it, 1) + "%" } ?: "—")
    KeyValue("IV", l.iv?.let { num(it, 1) + "%" } ?: "—")
    KeyValue("Delta", num(l.delta))
    KeyValue("Gamma", num(l.gamma, 4))
    KeyValue("Theta/day", num(l.theta))
    KeyValue("Vega", num(l.vega))
    KeyValue("OI", lakh(l.oi))
    KeyValue("Volume", lakh(l.volume))
    l.buildup?.let { KeyValue("Since yesterday", words(it)) }
    l.ltp?.let { KeyValue("One lot costs", "₹" + num(it * lot, 0)) }
}
