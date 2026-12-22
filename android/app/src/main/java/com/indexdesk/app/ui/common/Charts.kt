package com.indexdesk.app.ui.common

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.indexdesk.app.data.Bar
import com.indexdesk.app.ui.theme.Down
import com.indexdesk.app.ui.theme.Line
import com.indexdesk.app.ui.theme.Muted
import com.indexdesk.app.ui.theme.Numbers
import com.indexdesk.app.ui.theme.Up
import java.time.Instant
import java.time.format.DateTimeFormatter
import kotlin.math.max
import kotlin.math.min

data class HLine(val price: Double, val color: Color, val label: String)

private val barTime = DateTimeFormatter.ofPattern("d MMM HH:mm").withZone(IST)
private val barDay = DateTimeFormatter.ofPattern("d MMM yyyy").withZone(IST)

/** Candles with horizontal levels. Drag or tap to read a bar. */
@Composable
fun CandleChart(bars: List<Bar>, lines: List<HLine>, daily: Boolean = false, height: Dp = 240.dp) {
    if (bars.isEmpty()) {
        Empty("No price history yet")
        return
    }
    val measurer = rememberTextMeasurer()
    var picked by remember(bars) { mutableStateOf<Int?>(null) }
    val shown = picked?.let { bars.getOrNull(it) } ?: bars.last()
    Column {
        val stamp = (if (daily) barDay else barTime).format(Instant.ofEpochSecond(shown.t))
        Text(
            "$stamp   O ${num(shown.o)}  H ${num(shown.h)}  L ${num(shown.l)}  C ${num(shown.c)}",
            style = MaterialTheme.typography.labelSmall.merge(Numbers), color = Muted,
        )
        Canvas(
            Modifier
                .fillMaxWidth()
                .height(height)
                .pointerInput(bars) {
                    detectTapGestures { o -> picked = ((o.x / size.width) * bars.size).toInt().coerceIn(0, bars.lastIndex) }
                }
                .pointerInput(bars) {
                    detectHorizontalDragGestures(onDragEnd = { picked = null }) { change, _ ->
                        picked = ((change.position.x / size.width) * bars.size).toInt().coerceIn(0, bars.lastIndex)
                    }
                },
        ) {
            val labelW = 58.dp.toPx()
            val w = size.width - labelW
            var lo = bars.minOf { it.l }
            var hi = bars.maxOf { it.h }
            val span = hi - lo
            val keep = lines.filter { it.price in (lo - span * 0.35)..(hi + span * 0.35) }
            keep.forEach { lo = min(lo, it.price); hi = max(hi, it.price) }
            val pad = (hi - lo) * 0.04 + 0.01
            lo -= pad; hi += pad
            fun y(p: Double) = (size.height * (1 - (p - lo) / (hi - lo))).toFloat()
            val step = w / bars.size
            val body = max(1f, step * 0.62f)
            for (g in 1..3) {
                val gy = size.height * g / 4f
                drawLine(Line, Offset(0f, gy), Offset(w, gy), strokeWidth = 1f)
            }
            bars.forEachIndexed { i, b ->
                val x = i * step + step / 2
                val c = if (b.c >= b.o) Up else Down
                drawLine(c, Offset(x, y(b.h)), Offset(x, y(b.l)), strokeWidth = max(1f, step * 0.12f))
                val top = y(max(b.o, b.c))
                val bottom = y(min(b.o, b.c))
                drawRect(c, Offset(x - body / 2, top), Size(body, max(1f, bottom - top)))
            }
            val small = TextStyle(fontSize = 9.sp, fontFeatureSettings = "tnum")
            keep.forEach { l ->
                val ly = y(l.price)
                drawLine(l.color, Offset(0f, ly), Offset(w, ly), strokeWidth = 1.5f, pathEffect = PathEffect.dashPathEffect(floatArrayOf(10f, 8f)))
                val t = measurer.measure("${l.label} ${num(l.price, 0)}", small.copy(color = l.color))
                drawText(t, topLeft = Offset(w + 3f, (ly - t.size.height / 2f).coerceIn(0f, size.height - t.size.height)))
            }
            val last = bars.last().c
            val lt = measurer.measure(num(last, 1), small.copy(color = Color.White))
            drawText(lt, topLeft = Offset(w + 3f, (y(last) - lt.size.height / 2f).coerceIn(0f, size.height - lt.size.height)))
            picked?.let { i ->
                val x = i * step + step / 2
                drawLine(Muted, Offset(x, 0f), Offset(x, size.height), strokeWidth = 1f)
            }
        }
    }
}

/** A plain line, for 30-day closes and equity curves. */
@Composable
fun Sparkline(values: List<Double>, color: Color, height: Dp = 64.dp, zeroLine: Boolean = false) {
    if (values.size < 2) return
    Canvas(Modifier.fillMaxWidth().height(height)) {
        var lo = values.min()
        var hi = values.max()
        if (zeroLine) { lo = min(lo, 0.0); hi = max(hi, 0.0) }
        if (hi - lo < 1e-9) { hi += 1; lo -= 1 }
        fun y(v: Double) = (size.height * (1 - (v - lo) / (hi - lo))).toFloat()
        val dx = size.width / (values.size - 1)
        val path = Path()
        values.forEachIndexed { i, v -> if (i == 0) path.moveTo(0f, y(v)) else path.lineTo(i * dx, y(v)) }
        if (zeroLine) drawLine(Line, Offset(0f, y(0.0)), Offset(size.width, y(0.0)), strokeWidth = 1f)
        drawPath(path, color, style = Stroke(width = 2.5f))
    }
}
