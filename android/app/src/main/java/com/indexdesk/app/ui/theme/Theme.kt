package com.indexdesk.app.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

val Up = Color(0xFF2ECC71)
val Down = Color(0xFFFF5C5C)
val Amber = Color(0xFFFFB020)
val Muted = Color(0xFF8B93A1)
val Panel = Color(0xFF181B21)
val PanelHigh = Color(0xFF20242C)
val Line = Color(0xFF2A2F38)

private val scheme = darkColorScheme(
    primary = Color(0xFF6EA8FE),
    onPrimary = Color(0xFF071526),
    secondary = Up,
    tertiary = Amber,
    background = Color(0xFF0F1115),
    onBackground = Color(0xFFE6E8EC),
    surface = Color(0xFF0F1115),
    onSurface = Color(0xFFE6E8EC),
    surfaceVariant = Panel,
    onSurfaceVariant = Color(0xFFB4BAC5),
    surfaceContainer = Panel,
    surfaceContainerHigh = PanelHigh,
    surfaceContainerHighest = PanelHigh,
    outline = Line,
    outlineVariant = Line,
    error = Down,
)

/** Digits line up in columns of prices. */
val Numbers = TextStyle(fontFeatureSettings = "tnum")

private val base = Typography()
private val type = base.copy(
    titleLarge = base.titleLarge.copy(fontWeight = FontWeight.SemiBold, fontSize = 20.sp),
    titleMedium = base.titleMedium.copy(fontWeight = FontWeight.SemiBold),
    labelSmall = base.labelSmall.copy(letterSpacing = 0.3.sp),
)

@Composable
fun IndexDeskTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = scheme, typography = type, content = content)
}

fun signColor(x: Double?): Color = when {
    x == null || x == 0.0 -> Muted
    x > 0 -> Up
    else -> Down
}
