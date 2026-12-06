package com.rexa.player

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.MediaMetadataRetriever
import android.net.Uri
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.max

fun fmtTime(seconds: Float): String {
    val total = seconds.toInt().coerceAtLeast(0)
    return "%02d:%02d".format(total / 60, total % 60)
}

fun fmtTimeMs(millis: Long): String = fmtTime(millis / 1000f)

fun fmtRate(hz: Int): String {
    if (hz <= 0) return "—"
    val khz = hz / 1000f
    return if (khz % 1f == 0f) "${khz.toInt()} kHz" else "%.1f kHz".format(khz)
}

/**
 * Serializes content-provider (SAF) access. Android 11's ActivityThread
 * provider cache is not safe for concurrent `acquireUnstableProvider` calls:
 * two threads opening `content://com.android.externalstorage.documents/...` at
 * the same time can crash inside libbinder (observed SIGSEGV in
 * RefBase::decStrong via IActivityManager.getContentProvider). Metadata reads
 * and cover loads run on several IO threads, so funnel them through one lock.
 */
internal val contentProviderLock = Any()

fun loadCover(context: Context, uri: Uri, targetPx: Int): Bitmap? {
    val retriever = MediaMetadataRetriever()
    val art = try {
        synchronized(contentProviderLock) {
            retriever.setDataSource(context, uri)
            retriever.embeddedPicture
        }
    } catch (_: Exception) {
        null
    } finally {
        runCatching { retriever.release() }
    } ?: return null

    return try {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(art, 0, art.size, bounds)
        var sample = 1
        while (max(bounds.outWidth, bounds.outHeight) / sample > targetPx * 2) sample *= 2
        val options = BitmapFactory.Options().apply { inSampleSize = sample }
        val decoded = BitmapFactory.decodeByteArray(art, 0, art.size, options) ?: return null
        val scale = targetPx.toFloat() / max(decoded.width, decoded.height)
        if (scale < 1f) {
            Bitmap.createScaledBitmap(
                decoded,
                max(1, (decoded.width * scale).toInt()),
                max(1, (decoded.height * scale).toInt()),
                true,
            )
        } else {
            decoded
        }
    } catch (_: Exception) {
        null
    }
}

@Composable
fun CoverCard(cover: Bitmap?, modifier: Modifier = Modifier, accent: Color = RexaColors.Crimson) {
    val shape = RoundedCornerShape(28.dp)
    Box(
        modifier = modifier
            .shadow(28.dp, shape, ambientColor = accent.copy(alpha = 0.45f), spotColor = accent.copy(alpha = 0.45f))
            .clip(shape)
            .background(Brush.linearGradient(listOf(RexaColors.SurfaceRaised, RexaColors.Midnight)))
            .border(1.dp, accent.copy(alpha = 0.45f), shape),
        contentAlignment = Alignment.Center,
    ) {
        if (cover != null) {
            Image(
                bitmap = cover.asImageBitmap(),
                contentDescription = "Album cover",
                contentScale = ContentScale.Fit,
                modifier = Modifier.fillMaxSize(),
            )
            Box(
                Modifier
                    .fillMaxSize()
                    .background(
                        Brush.verticalGradient(
                            listOf(Color.Transparent, Color.Transparent, RexaColors.Midnight.copy(alpha = 0.18f)),
                        ),
                    ),
            )
        } else {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text(
                    text = "REXA",
                    color = RexaColors.CrimsonSoft,
                    fontSize = 30.sp,
                    fontWeight = FontWeight.Bold,
                )
                Spacer(Modifier.height(4.dp))
                Text(
                    text = "ANECHOIC ENGINE",
                    color = RexaColors.TextSecondary,
                    fontSize = 9.sp,
                    letterSpacing = 1.5.sp,
                )
            }
        }
    }
}

fun coverAccent(cover: Bitmap?): Color {
    if (cover == null) return RexaColors.Crimson
    return runCatching {
        val small = if (cover.width > 24) Bitmap.createScaledBitmap(cover, 16, 16, true) else cover
        var r = 0L; var g = 0L; var b = 0L; var n = 0L
        for (y in 0 until small.height) for (x in 0 until small.width) {
            val px = small.getPixel(x, y)
            val a = (px ushr 24) and 0xff
            if (a < 64) continue
            r += (px shr 16) and 0xff
            g += (px shr 8) and 0xff
            b += px and 0xff
            n++
        }
        if (n == 0L) return RexaColors.Crimson
        val avgR = (r / n).toInt()
        val avgG = (g / n).toInt()
        val avgB = (b / n).toInt()
        // Preserve cover character, lightly boost saturation/brightness for dark UI.
        val maxC = maxOf(avgR, avgG, avgB).coerceAtLeast(1)
        val minC = minOf(avgR, avgG, avgB)
        val satBoost = if (maxC - minC < 28) 1.15f else 1f
        fun boost(c: Int): Float = (((c / 255f - 0.5f) * satBoost) + 0.5f).coerceIn(0.12f, 1f)
        val rr = boost(avgR); val gg = boost(avgG); val bb = boost(avgB)
        val luma = 0.2126f * rr + 0.7152f * gg + 0.0722f * bb
        val lift = if (luma < 0.28f) (0.28f - luma) * 0.55f else 0f
        Color((rr + lift).coerceIn(0f, 1f), (gg + lift).coerceIn(0f, 1f), (bb + lift).coerceIn(0f, 1f))
    }.getOrDefault(RexaColors.Crimson)
}

@Composable
fun StreamInfoStrip(
    sampleRate: String,
    outputInfo: String,
    captureRunning: Boolean,
    dspEnabled: Boolean,
    usbDacEnabled: Boolean = false,
    bitPerfectEnabled: Boolean = false,
    engineReady: Boolean,
    modifier: Modifier = Modifier,
    accent: Color = RexaColors.Crimson,
) {
    val dspActive = dspEnabled && !bitPerfectEnabled
    val dspLabel = if (bitPerfectEnabled) "BYPASS" else if (dspEnabled) "ANECHOIC" else "DIRECT"
    val dspColor = if (dspActive) RexaColors.Success else RexaColors.TextSecondary
    val outShort = outputInfo.substringBefore(" burst=")
    Card(
        modifier = modifier,
        colors = CardDefaults.cardColors(containerColor = RexaColors.Surface.copy(alpha = 0.72f)),
        shape = RoundedCornerShape(16.dp),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 14.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            StreamMeta(label = "IN", value = if (captureRunning) "CAPTURE" else sampleRate, accent = accent)
            DotSep()
            StreamMeta(label = "OUT", value = outShort.ifBlank { sampleRate }, accent = accent)
            DotSep()
            Text(
                text = dspLabel,
                color = dspColor,
                fontSize = 10.sp,
                fontWeight = FontWeight.Bold,
                letterSpacing = 0.8.sp,
                maxLines = 1,
            )
            if (usbDacEnabled) {
                Spacer(Modifier.width(6.dp))
                Text(
                    text = "USB DAC",
                    color = accent,
                    fontSize = 10.sp,
                    fontWeight = FontWeight.Bold,
                    letterSpacing = 0.8.sp,
                    maxLines = 1,
                )
            }
            if (bitPerfectEnabled) {
                Spacer(Modifier.width(6.dp))
                Text(
                    text = "BIT-PERFECT",
                    color = accent,
                    fontSize = 10.sp,
                    fontWeight = FontWeight.Bold,
                    letterSpacing = 0.8.sp,
                    maxLines = 1,
                )
            }
            Spacer(Modifier.weight(1f))
            Box(
                Modifier
                    .size(6.dp)
                    .clip(RoundedCornerShape(3.dp))
                    .background(if (engineReady) RexaColors.Success else accent),
            )
            Spacer(Modifier.width(6.dp))
            Text(
                text = if (engineReady) "HRIR" else "LOADING",
                color = RexaColors.TextSecondary,
                fontSize = 10.sp,
                fontWeight = FontWeight.Medium,
                letterSpacing = 0.6.sp,
                maxLines = 1,
            )
        }
    }
}

@Composable
private fun StreamMeta(label: String, value: String, accent: Color = RexaColors.Crimson) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(
            text = label,
            color = accent.copy(alpha = 0.95f),
            fontSize = 9.sp,
            fontWeight = FontWeight.Bold,
            letterSpacing = 0.8.sp,
        )
        Spacer(Modifier.width(5.dp))
        Text(
            text = value,
            color = RexaColors.TextPrimary,
            fontSize = 11.sp,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
        )
    }
}

@Composable
private fun DotSep() {
    Text(
        text = "·",
        color = RexaColors.TextSecondary.copy(alpha = 0.45f),
        fontSize = 12.sp,
        modifier = Modifier.padding(horizontal = 10.dp),
    )
}
