package com.indexdesk.app.ui.common

import java.text.NumberFormat
import java.time.Duration
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlin.math.abs
import kotlin.math.roundToLong

val IST: ZoneId = ZoneId.of("Asia/Kolkata")
private val india = Locale.forLanguageTag("en-IN")
private val hm = DateTimeFormatter.ofPattern("HH:mm", india)
private val hms = DateTimeFormatter.ofPattern("HH:mm:ss", india)
private val dm = DateTimeFormatter.ofPattern("d MMM", india)
private val dmhm = DateTimeFormatter.ofPattern("d MMM, HH:mm", india)

private fun nf(digits: Int): NumberFormat = NumberFormat.getNumberInstance(india).apply {
    minimumFractionDigits = digits
    maximumFractionDigits = digits
}

/** 26,012.35 — Indian digit grouping. */
fun num(x: Double?, digits: Int = 2): String = if (x == null || x.isNaN()) "—" else nf(digits).format(x)

fun signed(x: Double?, digits: Int = 2): String = when {
    x == null || x.isNaN() -> "—"
    x > 0 -> "+" + num(x, digits)
    else -> num(x, digits)
}

fun pct(x: Double?, digits: Int = 2): String = if (x == null) "—" else signed(x, digits) + "%"

/** ₹1,23,456 or −₹2,300. */
fun rupees(x: Double?, digits: Int = 0): String = when {
    x == null -> "—"
    x < 0 -> "−₹" + nf(digits).format(abs(x))
    else -> "₹" + nf(digits).format(x)
}

fun signedRupees(x: Double?): String = when {
    x == null -> "—"
    x > 0 -> "+" + rupees(x)
    else -> rupees(x)
}

/** ₹3,200 cr */
fun crore(x: Double?): String = if (x == null) "—" else (if (x > 0) "+" else "") + nf(0).format(x.roundToLong()) + " cr"

fun usd(x: Double?): String = if (x == null) "—" else "$" + String.format(Locale.US, if (x < 1) "%.3f" else "%.2f", x)

fun parseTime(s: String?): OffsetDateTime? = s?.let { runCatching { OffsetDateTime.parse(it) }.getOrNull() }

fun timeIst(s: String?): String = parseTime(s)?.atZoneSameInstant(IST)?.format(hm) ?: "—"
fun timeSecIst(s: String?): String = parseTime(s)?.atZoneSameInstant(IST)?.format(hms) ?: "—"

/** "14:05" today, "3 Dec, 14:05" otherwise. */
fun whenIst(s: String?): String {
    val t = parseTime(s)?.atZoneSameInstant(IST) ?: return "—"
    return if (t.toLocalDate() == LocalDate.now(IST)) t.format(hm) else t.format(dmhm)
}

fun dayMonth(s: String?): String = s?.let { runCatching { LocalDate.parse(it.take(10)).format(dm) }.getOrNull() } ?: "—"

fun ago(s: String?): String {
    val t = parseTime(s) ?: return ""
    val m = Duration.between(t, OffsetDateTime.now()).toMinutes()
    return when {
        m < 1 -> "just now"
        m < 60 -> "$m min ago"
        m < 24 * 60 -> "${m / 60} h ago"
        else -> "${m / 1440} d ago"
    }
}

fun secondsLeft(s: String?): Long = parseTime(s)?.let { Duration.between(OffsetDateTime.now(), it).seconds } ?: 0

/** BUY_CE -> Buy call, SHORT_TERM -> Short term */
fun words(s: String?): String = s?.lowercase()?.replace('_', ' ')?.replaceFirstChar { it.uppercase() } ?: "—"

fun actionLabel(a: String): String = when (a) {
    "BUY_CE" -> "Buy call"
    "BUY_PE" -> "Buy put"
    "NO_TRADE" -> "No trade"
    else -> words(a)
}

fun shortModel(m: String): String = m.substringAfterLast('/').substringBefore(':')
