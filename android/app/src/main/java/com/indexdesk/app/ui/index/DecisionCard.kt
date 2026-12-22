package com.indexdesk.app.ui.index

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.indexdesk.app.data.Decision
import com.indexdesk.app.ui.common.Bullets
import com.indexdesk.app.ui.common.KeyValue
import com.indexdesk.app.ui.common.Pill
import com.indexdesk.app.ui.common.Section
import com.indexdesk.app.ui.common.actionColor
import com.indexdesk.app.ui.common.actionLabel
import com.indexdesk.app.ui.common.num
import com.indexdesk.app.ui.common.shortModel
import com.indexdesk.app.ui.common.usd
import com.indexdesk.app.ui.common.whenIst
import com.indexdesk.app.ui.theme.Down
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Numbers
import com.indexdesk.app.ui.theme.Up

private val roles = mapOf("scout" to "Scout", "decider" to "Decider", "shadow" to "Compared")

/** One model's answer: what it chose, why, and what the app's checks said. Tap to open. */
@Composable
fun DecisionCard(d: Decision, onFacts: (Long) -> Unit) {
    var open by rememberSaveable(d.id) { mutableStateOf(false) }
    Section(onClick = { open = !open }) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(whenIst(d.ts), style = MaterialTheme.typography.labelMedium.merge(Numbers), color = Muted)
            d.index?.let { Text(it, style = MaterialTheme.typography.labelMedium) }
            Pill(actionLabel(d.action), actionColor(d.action))
            if (d.action != "NO_TRADE") Text("${num(d.confidence, 0)}%", style = MaterialTheme.typography.labelMedium.merge(Numbers))
            Spacer(Modifier.weight(1f))
            Text("${roles[d.role] ?: d.role} · ${shortModel(d.model)}", color = Muted, style = MaterialTheme.typography.labelSmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Text(d.outcome, style = MaterialTheme.typography.bodySmall, color = if (d.valid) Up else MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 4.dp))
        if (!open) {
            if (d.thesis.isNotBlank()) Text(d.thesis, color = Muted, style = MaterialTheme.typography.bodySmall, maxLines = 2, overflow = TextOverflow.Ellipsis)
            return@Section
        }
        Spacer(Modifier.height(6.dp))
        if (d.thesis.isNotBlank()) Text(d.thesis, style = MaterialTheme.typography.bodyMedium)
        d.plan?.takeIf { d.action != "NO_TRADE" }?.let { p ->
            Spacer(Modifier.height(8.dp))
            Text("Index levels chosen by the model", style = MaterialTheme.typography.labelMedium, color = Muted)
            KeyValue("Enter between", "${num(p.entryLow, 1)} – ${num(p.entryHigh, 1)}")
            KeyValue("Stop (wrong below/above)", num(p.stop, 1), Down)
            KeyValue("Target 1 / 2", "${num(p.target1, 1)} / ${num(p.target2, 1)}", Up)
            KeyValue("Entry valid / max hold", "${p.validMinutes} min / ${p.maxHoldMinutes} min")
            if (p.invalidation.isNotEmpty()) { Text("Proves it wrong", style = MaterialTheme.typography.labelMedium, color = Muted); Bullets(p.invalidation) }
            if (p.risks.isNotEmpty()) { Text("Risks", style = MaterialTheme.typography.labelMedium, color = Muted); Bullets(p.risks) }
            if (p.evidence.isNotEmpty()) Text("Cites ${p.evidence.joinToString(", ")}", color = Muted, style = MaterialTheme.typography.labelSmall)
        }
        d.premiums?.let { r ->
            Spacer(Modifier.height(8.dp))
            Text("Option prices worked out by the app (${r.symbol ?: r.contract})", style = MaterialTheme.typography.labelMedium, color = Muted)
            KeyValue("Pay at most", "₹" + num(r.entryLimit))
            KeyValue("Stop-loss", "₹" + num(r.stop), Down)
            KeyValue("Targets", "₹${num(r.target1)} / ₹${num(r.target2)}", Up)
            KeyValue("Reward to risk after costs", "${num(r.riskReward)} / ${num(r.riskReward2)}")
            KeyValue("Costs per unit (round trip)", "₹" + num(r.cost))
        }
        if (d.checks.isNotEmpty()) {
            Spacer(Modifier.height(8.dp))
            Text("App checks", style = MaterialTheme.typography.labelMedium, color = Muted)
            d.checks.forEach { c ->
                Row(Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
                    Text(if (c.ok) "✓" else "✗", color = if (c.ok) Up else Down, modifier = Modifier.width(18.dp))
                    Text(c.detail, style = MaterialTheme.typography.bodySmall)
                }
            }
        }
        Text(
            listOfNotNull(d.provider?.let { "via $it" }, d.latencyMs?.let { "${it / 1000.0}s" }, d.costUsd?.let { usd(it) }).joinToString(" · "),
            color = Muted, style = MaterialTheme.typography.labelSmall, modifier = Modifier.padding(top = 6.dp),
        )
        d.packetId?.let { id -> TextButton(onClick = { onFacts(id) }) { Text("See the facts the model read") } }
    }
}
