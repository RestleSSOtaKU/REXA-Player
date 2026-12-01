package com.rexa.player

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

object RexaColors {
    val Midnight: Color = Color(0xFF07070A)
    val Surface: Color = Color(0xFF121218)
    val SurfaceRaised: Color = Color(0xFF1A1A22)
    val Crimson: Color = Color(0xFFE11D48)
    val CrimsonSoft: Color = Color(0xFFFF4D6D)
    val CrimsonDim: Color = Color(0xFF5A1024)
    val TextPrimary: Color = Color(0xFFF5F5F7)
    val TextSecondary: Color = Color(0xFFA1A1AA)
    val Success: Color = Color(0xFF34D399)
}

@Composable
fun RexaTheme(accent: Color = RexaColors.Crimson, content: @Composable () -> Unit) {
    // Android is the crimson-midnight REXA edition; accent follows cover art like desktop.
    val scheme = darkColorScheme(
        primary = accent,
        onPrimary = Color.White,
        secondary = accent.copy(alpha = 0.85f),
        background = RexaColors.Midnight,
        onBackground = RexaColors.TextPrimary,
        surface = RexaColors.Surface,
        onSurface = RexaColors.TextPrimary,
        surfaceVariant = RexaColors.SurfaceRaised,
        onSurfaceVariant = RexaColors.TextSecondary,
        error = RexaColors.CrimsonSoft,
    )
    MaterialTheme(colorScheme = scheme, content = content)
}
