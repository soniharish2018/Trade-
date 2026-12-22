package com.indexdesk.app.ui.common

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ErrorOutline
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.indexdesk.app.ui.theme.Amber
import com.indexdesk.app.ui.theme.Down
import com.indexdesk.app.ui.theme.Line
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Numbers
import com.indexdesk.app.ui.theme.Panel
import com.indexdesk.app.ui.theme.Up
import com.indexdesk.app.ui.theme.signColor
import kotlin.math.abs
import kotlin.math.min

@Composable
fun Section(title: String? = null, modifier: Modifier = Modifier, trailing: (@Composable RowScope.() -> Unit)? = null, onClick: (() -> Unit)? = null, content: @Composable ColumnScope.() -> Unit) {
    Surface(
        color = Panel,
        shape = RoundedCornerShape(14.dp),
        modifier = modifier
            .fillMaxWidth()
            .padding(horizontal = 12.dp, vertical = 5.dp)
            .clip(RoundedCornerShape(14.dp))
            .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier),
    ) {
        Column(Modifier.padding(14.dp)) {
            if (title != null || trailing != null) {
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                    if (title != null) Text(title, style = MaterialTheme.typography.titleSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.weight(1f))
                    trailing?.invoke(this)
                }
                Spacer(Modifier.height(8.dp))
            }
            content()
        }
    }
}

@Composable
fun KeyValue(label: String, value: String, valueColor: Color = MaterialTheme.colorScheme.onSurface, modifier: Modifier = Modifier) {
    Row(modifier.fillMaxWidth().padding(vertical = 3.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(label, color = Muted, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
        Text(value, color = valueColor, style = MaterialTheme.typography.bodyMedium.merge(Numbers), textAlign = TextAlign.End)
    }
}

@Composable
fun Stat(label: String, value: String, color: Color = MaterialTheme.colorScheme.onSurface, modifier: Modifier = Modifier) {
    Column(modifier) {
        Text(label, color = Muted, style = MaterialTheme.typography.labelSmall)
        Text(value, color = color, style = MaterialTheme.typography.titleSmall.merge(Numbers), maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
fun Pill(text: String, color: Color, filled: Boolean = false) {
    Box(
        Modifier
            .clip(RoundedCornerShape(50))
            .background(if (filled) color else color.copy(alpha = 0.14f))
            .padding(horizontal = 8.dp, vertical = 2.dp),
    ) {
        Text(text, color = if (filled) Color.Black else color, fontSize = 11.sp, fontWeight = FontWeight.SemiBold, maxLines = 1)
    }
}

fun actionColor(a: String?): Color = when (a) {
    "BUY_CE" -> Up
    "BUY_PE" -> Down
    else -> Muted
}

fun outlookColor(o: String?): Color = when {
    o == null -> Muted
    o.contains("Bullish") -> Up
    o.contains("Bearish") -> Down
    else -> Amber
}

fun statusColor(s: String?): Color = when (s) {
    "LIVE" -> Up
    "DELAYED" -> Amber
    else -> Muted
}

/** A bar from -100 to +100 with the zero in the middle. */
@Composable
fun ScoreBar(score: Double?, modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(3.dp)).background(Line)) {
        if (score != null) {
            val f = (min(abs(score), 100.0) / 200.0).toFloat()
            Row(Modifier.fillMaxSize()) {
                if (score >= 0) {
                    Spacer(Modifier.weight(0.5f))
                    Box(Modifier.weight(f.coerceAtLeast(0.001f)).fillMaxSize().background(Up))
                    Spacer(Modifier.weight((0.5f - f).coerceAtLeast(0.001f)))
                } else {
                    Spacer(Modifier.weight((0.5f - f).coerceAtLeast(0.001f)))
                    Box(Modifier.weight(f.coerceAtLeast(0.001f)).fillMaxSize().background(Down))
                    Spacer(Modifier.weight(0.5f))
                }
            }
        }
    }
}

@Composable
fun ScoreRow(label: String, score: Double?, reason: String? = null) {
    Column(Modifier.padding(vertical = 5.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(label, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
            Text(if (score == null) "n/a" else signed(score, 0), color = signColor(score), style = MaterialTheme.typography.bodyMedium.merge(Numbers))
        }
        Spacer(Modifier.height(4.dp))
        ScoreBar(score)
        if (!reason.isNullOrBlank()) Text(reason, color = Muted, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 3.dp))
    }
}

@Composable
fun ChangeText(change: Double?, pct: Double?, big: Boolean = false) {
    Text(
        "${signed(change)} (${pct(pct)})",
        color = signColor(change),
        style = (if (big) MaterialTheme.typography.titleMedium else MaterialTheme.typography.bodyMedium).merge(Numbers),
    )
}

@Composable
fun Loading() {
    Box(Modifier.fillMaxSize().padding(40.dp), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
}

@Composable
fun Failed(message: String, onRetry: (() -> Unit)? = null) {
    Column(Modifier.fillMaxWidth().padding(32.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        Icon(Icons.Filled.ErrorOutline, null, tint = Down, modifier = Modifier.size(36.dp))
        Spacer(Modifier.height(8.dp))
        Text(message, textAlign = TextAlign.Center, color = MaterialTheme.colorScheme.onSurfaceVariant)
        if (onRetry != null) {
            Spacer(Modifier.height(12.dp))
            OutlinedButton(onClick = onRetry) { Text("Try again") }
        }
    }
}

@Composable
fun Empty(text: String) {
    Text(text, color = Muted, textAlign = TextAlign.Center, modifier = Modifier.fillMaxWidth().padding(28.dp))
}

@Composable
fun Banner(text: String, color: Color, action: String? = null, onAction: (() -> Unit)? = null) {
    Row(
        Modifier
            .fillMaxWidth()
            .padding(horizontal = 12.dp, vertical = 5.dp)
            .clip(RoundedCornerShape(12.dp))
            .background(color.copy(alpha = 0.12f))
            .border(1.dp, color.copy(alpha = 0.4f), RoundedCornerShape(12.dp))
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(text, color = color, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
        if (action != null && onAction != null) {
            Spacer(Modifier.width(8.dp))
            TextButton(onClick = onAction) { Text(action, color = color, fontWeight = FontWeight.SemiBold) }
        }
    }
}

@Composable
fun Confirm(title: String, text: String, confirm: String, danger: Boolean = false, onConfirm: () -> Unit, onDismiss: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = { Text(text) },
        confirmButton = {
            Button(
                onClick = { onConfirm(); onDismiss() },
                colors = if (danger) ButtonDefaults.buttonColors(containerColor = Down, contentColor = Color.White) else ButtonDefaults.buttonColors(),
            ) { Text(confirm) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
fun Bullets(items: List<String>, color: Color = MaterialTheme.colorScheme.onSurfaceVariant) {
    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
        items.forEach { Text("• $it", color = color, style = MaterialTheme.typography.bodySmall) }
    }
}
