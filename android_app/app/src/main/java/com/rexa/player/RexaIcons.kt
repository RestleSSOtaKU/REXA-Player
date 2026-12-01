package com.rexa.player

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.path
import androidx.compose.ui.unit.dp

// Compact, offline-safe icons so the Android build does not depend on
// material-icons-extended being present in Gradle caches.
object RexaIcons {
    val Menu: ImageVector by lazy {
        ImageVector.Builder("RexaMenu", 24.dp, 24.dp, 24f, 24f).apply {
            path(fill = SolidColor(Color.Black)) {
                moveTo(3f, 6f); lineTo(21f, 6f); lineTo(21f, 8f); lineTo(3f, 8f); close()
                moveTo(3f, 11f); lineTo(21f, 11f); lineTo(21f, 13f); lineTo(3f, 13f); close()
                moveTo(3f, 16f); lineTo(21f, 16f); lineTo(21f, 18f); lineTo(3f, 18f); close()
            }
        }.build()
    }

    val Play: ImageVector by lazy {
        ImageVector.Builder("RexaPlay", 24.dp, 24.dp, 24f, 24f).apply {
            path(fill = SolidColor(Color.Black)) {
                moveTo(8f, 5.5f); lineTo(19f, 12f); lineTo(8f, 18.5f); close()
            }
        }.build()
    }

    val Pause: ImageVector by lazy {
        ImageVector.Builder("RexaPause", 24.dp, 24.dp, 24f, 24f).apply {
            path(fill = SolidColor(Color.Black)) {
                moveTo(7f, 5f); lineTo(10f, 5f); lineTo(10f, 19f); lineTo(7f, 19f); close()
                moveTo(14f, 5f); lineTo(17f, 5f); lineTo(17f, 19f); lineTo(14f, 19f); close()
            }
        }.build()
    }

    val SkipPrevious: ImageVector by lazy {
        ImageVector.Builder("RexaSkipPrevious", 24.dp, 24.dp, 24f, 24f).apply {
            path(fill = SolidColor(Color.Black)) {
                moveTo(6f, 5f); lineTo(8f, 5f); lineTo(8f, 19f); lineTo(6f, 19f); close()
                moveTo(18f, 5.5f); lineTo(18f, 18.5f); lineTo(9f, 12f); close()
            }
        }.build()
    }

    val SkipNext: ImageVector by lazy {
        ImageVector.Builder("RexaSkipNext", 24.dp, 24.dp, 24f, 24f).apply {
            path(fill = SolidColor(Color.Black)) {
                moveTo(16f, 5f); lineTo(18f, 5f); lineTo(18f, 19f); lineTo(16f, 19f); close()
                moveTo(6f, 5.5f); lineTo(15f, 12f); lineTo(6f, 18.5f); close()
            }
        }.build()
    }

    val Shuffle: ImageVector by lazy {
        ImageVector.Builder("RexaShuffle", 24.dp, 24.dp, 24f, 24f).apply {
            path(
                stroke = SolidColor(Color.Black),
                strokeLineWidth = 2f,
                strokeLineCap = StrokeCap.Round,
                strokeLineJoin = StrokeJoin.Round,
            ) {
                moveTo(16f, 3f); lineTo(21f, 3f); lineTo(21f, 8f)
                moveTo(4f, 20f); lineTo(21f, 3f)
                moveTo(21f, 16f); lineTo(21f, 21f); lineTo(16f, 21f)
                moveTo(15f, 15f); lineTo(21f, 21f)
                moveTo(4f, 4f); lineTo(9f, 9f)
            }
        }.build()
    }

    val Volume: ImageVector by lazy {
        ImageVector.Builder("RexaVolume", 24.dp, 24.dp, 24f, 24f).apply {
            path(fill = SolidColor(Color.Black)) {
                moveTo(4f, 9f); lineTo(8f, 9f); lineTo(13f, 5f); lineTo(13f, 19f); lineTo(8f, 15f); lineTo(4f, 15f); close()
            }
            path(
                stroke = SolidColor(Color.Black),
                strokeLineWidth = 1.8f,
                strokeLineCap = StrokeCap.Round,
            ) {
                moveTo(16f, 9.5f); curveTo(17.2f, 10.7f, 17.2f, 13.3f, 16f, 14.5f)
                moveTo(18.8f, 7.2f); curveTo(21f, 9.8f, 21f, 14.2f, 18.8f, 16.8f)
            }
        }.build()
    }

    val Search: ImageVector by lazy {
        ImageVector.Builder("RexaSearch", 24.dp, 24.dp, 24f, 24f).apply {
            path(
                stroke = SolidColor(Color.Black),
                strokeLineWidth = 2f,
                strokeLineCap = StrokeCap.Round,
            ) {
                moveTo(11f, 4f)
                curveTo(14.866f, 4f, 18f, 7.134f, 18f, 11f)
                curveTo(18f, 14.866f, 14.866f, 18f, 11f, 18f)
                curveTo(7.134f, 18f, 4f, 14.866f, 4f, 11f)
                curveTo(4f, 7.134f, 7.134f, 4f, 11f, 4f)
                moveTo(16.5f, 16.5f); lineTo(21f, 21f)
            }
        }.build()
    }

    val Close: ImageVector by lazy {
        ImageVector.Builder("RexaClose", 24.dp, 24.dp, 24f, 24f).apply {
            path(
                stroke = SolidColor(Color.Black),
                strokeLineWidth = 2f,
                strokeLineCap = StrokeCap.Round,
            ) {
                moveTo(6f, 6f); lineTo(18f, 18f)
                moveTo(18f, 6f); lineTo(6f, 18f)
            }
        }.build()
    }

    val Music: ImageVector by lazy {
        ImageVector.Builder("RexaMusic", 24.dp, 24.dp, 24f, 24f).apply {
            path(fill = SolidColor(Color.Black)) {
                moveTo(19f, 3f); lineTo(19f, 15.5f)
                curveTo(19f, 17.43f, 17.43f, 19f, 15.5f, 19f)
                curveTo(13.57f, 19f, 12f, 17.43f, 12f, 15.5f)
                curveTo(12f, 13.57f, 13.57f, 12f, 15.5f, 12f)
                curveTo(16.04f, 12f, 16.55f, 12.12f, 17f, 12.34f)
                lineTo(17f, 7f); lineTo(9f, 8.5f); lineTo(9f, 17.5f)
                curveTo(9f, 19.43f, 7.43f, 21f, 5.5f, 21f)
                curveTo(3.57f, 21f, 2f, 19.43f, 2f, 17.5f)
                curveTo(2f, 15.57f, 3.57f, 14f, 5.5f, 14f)
                curveTo(6.04f, 14f, 6.55f, 14.12f, 7f, 14.34f)
                lineTo(7f, 6f); close()
            }
        }.build()
    }

    val Folder: ImageVector by lazy {
        ImageVector.Builder("RexaFolder", 24.dp, 24.dp, 24f, 24f).apply {
            path(fill = SolidColor(Color.Black)) {
                moveTo(10f, 4f); lineTo(12f, 6f); lineTo(20f, 6f)
                curveTo(21.1f, 6f, 22f, 6.9f, 22f, 8f)
                lineTo(22f, 18f)
                curveTo(22f, 19.1f, 21.1f, 20f, 20f, 20f)
                lineTo(4f, 20f)
                curveTo(2.9f, 20f, 2f, 19.1f, 2f, 18f)
                lineTo(2f, 6f)
                curveTo(2f, 4.9f, 2.9f, 4f, 4f, 4f)
                close()
            }
        }.build()
    }

    val Rescan: ImageVector by lazy {
        ImageVector.Builder("RexaRescan", 24.dp, 24.dp, 24f, 24f).apply {
            path(
                stroke = SolidColor(Color.Black),
                strokeLineWidth = 2f,
                strokeLineCap = StrokeCap.Round,
                strokeLineJoin = StrokeJoin.Round,
            ) {
                moveTo(20f, 12f)
                curveTo(20f, 16.418f, 16.418f, 20f, 12f, 20f)
                curveTo(8.7f, 20f, 5.86f, 17.99f, 4.64f, 15.1f)
                moveTo(4f, 12f)
                curveTo(4f, 7.582f, 7.582f, 4f, 12f, 4f)
                curveTo(15.3f, 4f, 18.14f, 6.01f, 19.36f, 8.9f)
                moveTo(20f, 5f); lineTo(20f, 9f); lineTo(16f, 9f)
                moveTo(4f, 19f); lineTo(4f, 15f); lineTo(8f, 15f)
            }
        }.build()
    }
}
