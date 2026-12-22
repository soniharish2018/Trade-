package com.indexdesk.app.ui.trades

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.indexdesk.app.data.Trade
import com.indexdesk.app.ui.common.Confirm
import com.indexdesk.app.ui.common.Pill
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.Stat
import com.indexdesk.app.ui.common.actionColor
import com.indexdesk.app.ui.common.actionLabel
import com.indexdesk.app.ui.common.num
import com.indexdesk.app.ui.common.signedRupees
import com.indexdesk.app.ui.common.whenIst
import com.indexdesk.app.ui.common.words
import com.indexdesk.app.ui.theme.Amber
import com.indexdesk.app.ui.theme.Down
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Up
import com.indexdesk.app.ui.theme.signColor

fun stateColor(s: String): Color = when (s) {
    "OPEN" -> Up
    "PROPOSED", "ENTERING", "EXITING" -> Amber
    "REJECTED" -> Down
    else -> Muted
}

@Composable
fun TradeCard(t: Trade, onOpen: () -> Unit, onExit: (() -> Unit)? = null, onApprove: (() -> Unit)? = null, onReject: (() -> Unit)? = null) {
    var askExit by remember { mutableStateOf(false) }
    Section(onClick = onOpen) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Pill(actionLabel(t.action), actionColor(t.action))
            Text(t.symbol, style = MaterialTheme.typography.titleSmall, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
            Pill(t.mode, if (t.mode == "LIVE") Down else Muted, filled = t.mode == "LIVE")
            Pill(words(t.state), stateColor(t.state))
        }
        Spacer(Modifier.height(8.dp))
        val pnl = if (t.active) t.unrealised else t.netPnl
        Row(Modifier.fillMaxWidth()) {
            Stat(if (t.entryPrice != null) "Bought at" else "Limit", num(t.entryPrice ?: t.entryLimit), modifier = Modifier.weight(1f))
            Stat(if (t.active) "Now" else "Sold avg", num(if (t.active) t.ltp else t.exitValue?.let { v -> if (t.filledQty > 0) v / t.filledQty else null }), modifier = Modifier.weight(1f))
            Stat(if (t.active) "P&L" else "Net P&L", signedRupees(pnl), signColor(pnl), Modifier.weight(1f))
        }
        Spacer(Modifier.height(6.dp))
        Row(Modifier.fillMaxWidth()) {
            Stat("Stop", num(t.stopNow ?: t.stopLoss), modifier = Modifier.weight(1f))
            Stat("Targets", "${num(t.target1)} / ${num(t.target2)}", modifier = Modifier.weight(2f))
        }
        Text(
            "${t.index} · ${t.lots} lot(s) × ${t.lotSize} · ${whenIst(t.createdAt)}" + (t.exitReason?.let { " · ${words(it)}" } ?: ""),
            style = MaterialTheme.typography.labelSmall, color = Muted, modifier = Modifier.padding(top = 6.dp),
        )
        if (t.state == "PROPOSED" && onApprove != null && onReject != null) {
            Row(Modifier.fillMaxWidth().padding(top = 8.dp)) {
                OutlinedButton(onClick = onReject, modifier = Modifier.weight(1f)) { Text("Reject") }
                Spacer(Modifier.width(10.dp))
                Button(onClick = onApprove, modifier = Modifier.weight(1f)) { Text("Approve") }
            }
        } else if (t.active && onExit != null && t.state in setOf("ENTERING", "OPEN")) {
            Button(
                onClick = { askExit = true },
                colors = ButtonDefaults.buttonColors(containerColor = Down, contentColor = Color.White),
                modifier = Modifier.fillMaxWidth().padding(top = 8.dp),
            ) { Text(if (t.state == "ENTERING") "Cancel entry" else "Exit now") }
        }
    }
    if (askExit && onExit != null) {
        Confirm(
            title = if (t.state == "ENTERING") "Cancel the entry?" else "Exit ${t.symbol} now?",
            text = if (t.state == "ENTERING") "The buy order is cancelled. Anything already bought is sold at once." else
                "The stop-loss order is turned into a sell at the best bid. ${if (t.mode == "LIVE") "This is a real order." else ""}",
            confirm = "Yes, exit",
            danger = true,
            onConfirm = onExit,
            onDismiss = { askExit = false },
        )
    }
}
