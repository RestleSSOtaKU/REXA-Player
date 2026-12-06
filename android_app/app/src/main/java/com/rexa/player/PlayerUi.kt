package com.rexa.player

import android.graphics.Bitmap
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.OutlinedIconButton
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
fun PlayerScreen(
    modifier: Modifier = Modifier,
    track: TrackItem?,
    cover: Bitmap?,
    accent: Color = RexaColors.Crimson,
    artist: String,
    sampleRate: Int,
    engineReady: Boolean,
    dspEnabled: Boolean,
    usbDacEnabled: Boolean,
    bitPerfectEnabled: Boolean,
    captureRunning: Boolean,
) {
    val rate = fmtRate(sampleRate)
    val glow = accent
    Box(
        modifier = modifier
            .fillMaxSize()
            .background(RexaColors.Midnight),
    ) {
        Box(
            Modifier
                .fillMaxWidth()
                .height(360.dp)
                .background(
                    Brush.verticalGradient(
                        listOf(glow.copy(alpha = 0.22f), Color.Transparent),
                    ),
                ),
        )
        Column(
            modifier = Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 20.dp, vertical = 12.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Spacer(Modifier.height(4.dp))

            CoverCard(
                cover = cover,
                accent = glow,
                modifier = Modifier
                    .fillMaxWidth()
                    .aspectRatio(1f),
            )

            Spacer(Modifier.height(14.dp))

            Text(
                text = track?.name ?: "No track loaded",
                color = RexaColors.TextPrimary,
                fontSize = 22.sp,
                fontWeight = FontWeight.SemiBold,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                textAlign = TextAlign.Center,
            )
            Spacer(Modifier.height(2.dp))
            Text(
                text = artist.ifBlank { "Pick a track from your library" },
                color = RexaColors.TextSecondary,
                fontSize = 13.sp,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                textAlign = TextAlign.Center,
            )

            Spacer(Modifier.weight(1f, fill = true))

            StreamInfoStrip(
                sampleRate = rate,
                outputInfo = NativeEngine.getOutputInfo(),
                captureRunning = captureRunning,
                dspEnabled = dspEnabled,
                usbDacEnabled = usbDacEnabled,
                bitPerfectEnabled = bitPerfectEnabled,
                engineReady = engineReady,
                accent = accent,
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(6.dp))
        }
    }
}

@Composable
fun PlaybackBar(
    modifier: Modifier = Modifier,
    track: TrackItem?,
    isPlaying: Boolean,
    progress: Float,
    durationSec: Float,
    volume: Float,
    dspEnabled: Boolean,
    usbDacEnabled: Boolean,
    bitPerfectEnabled: Boolean,
    shuffle: Boolean,
    captureRunning: Boolean,
    accent: Color = RexaColors.Crimson,
    onTogglePlay: () -> Unit,
    onPrev: () -> Unit,
    onNext: () -> Unit,
    onSeek: (Float) -> Unit,
    onVolume: (Float) -> Unit,
    onDsp: (Boolean) -> Unit,
    onUsbDac: (Boolean) -> Unit,
    onBitPerfect: (Boolean) -> Unit,
    onShuffle: (Boolean) -> Unit,
) {
    var seeking by remember { mutableStateOf(false) }
    var seekPos by remember { mutableFloatStateOf(0f) }
    val shownProgress = if (seeking) seekPos else progress.coerceIn(0f, 1f)
    val seekEnabled = track != null && !captureRunning && durationSec > 0f
    val transportEnabled = track != null && !captureRunning

    Column(
        modifier = modifier
            .fillMaxWidth()
            .background(
                Brush.verticalGradient(
                    listOf(
                        androidx.compose.ui.graphics.lerp(RexaColors.SurfaceRaised, accent, 0.10f).copy(alpha = 0.98f),
                        androidx.compose.ui.graphics.lerp(RexaColors.Surface, accent, 0.06f),
                    ),
                ),
            )
            .navigationBarsPadding()
            .padding(horizontal = 18.dp, vertical = 10.dp),
    ) {
        Slider(
            value = shownProgress,
            onValueChange = {
                seeking = true
                seekPos = it
            },
            onValueChangeFinished = {
                if (seeking) onSeek(seekPos)
                seeking = false
            },
            enabled = seekEnabled,
            colors = SliderDefaults.colors(
                thumbColor = accent,
                activeTrackColor = accent.copy(alpha = 0.9f),
                inactiveTrackColor = RexaColors.SurfaceRaised,
            ),
        )
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(fmtTime(shownProgress * durationSec), color = RexaColors.TextSecondary, fontSize = 11.sp)
            Text(fmtTime(durationSec), color = RexaColors.TextSecondary, fontSize = 11.sp)
        }

        Spacer(Modifier.height(10.dp))

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.Center,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            FilledIconButton(
                onClick = { onShuffle(!shuffle) },
                colors = IconButtonDefaults.filledIconButtonColors(
                    containerColor = if (shuffle) accent.copy(alpha = 0.25f) else RexaColors.SurfaceRaised,
                    contentColor = if (shuffle) accent else RexaColors.TextSecondary,
                ),
                modifier = Modifier.size(44.dp),
            ) {
                Icon(RexaIcons.Shuffle, contentDescription = "Shuffle", modifier = Modifier.size(20.dp))
            }
            Spacer(Modifier.width(14.dp))
            OutlinedIconButton(
                onClick = onPrev,
                enabled = transportEnabled,
                modifier = Modifier.size(56.dp),
                shape = CircleShape,
            ) {
                Icon(RexaIcons.SkipPrevious, contentDescription = "Previous", tint = RexaColors.TextPrimary)
            }
            Spacer(Modifier.width(18.dp))
            Button(
                onClick = onTogglePlay,
                enabled = transportEnabled,
                modifier = Modifier.size(74.dp),
                shape = CircleShape,
                colors = ButtonDefaults.buttonColors(
                    containerColor = accent,
                    contentColor = Color.White,
                    disabledContainerColor = RexaColors.SurfaceRaised,
                ),
            ) {
                Icon(
                    imageVector = if (isPlaying) RexaIcons.Pause else RexaIcons.Play,
                    contentDescription = if (isPlaying) "Pause" else "Play",
                    modifier = Modifier.size(30.dp),
                )
            }
            Spacer(Modifier.width(18.dp))
            OutlinedIconButton(
                onClick = onNext,
                enabled = transportEnabled,
                modifier = Modifier.size(56.dp),
                shape = CircleShape,
            ) {
                Icon(RexaIcons.SkipNext, contentDescription = "Next", tint = RexaColors.TextPrimary)
            }
            Spacer(Modifier.width(14.dp))
            Box(Modifier.size(44.dp))
        }

        Spacer(Modifier.height(12.dp))

        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = "DSP",
                color = if (bitPerfectEnabled) RexaColors.TextSecondary else RexaColors.TextPrimary,
                fontSize = 11.sp,
                fontWeight = FontWeight.Bold,
            )
            Spacer(Modifier.width(8.dp))
            Switch(
                checked = dspEnabled,
                enabled = !bitPerfectEnabled,
                onCheckedChange = onDsp,
                colors = SwitchDefaults.colors(
                    checkedThumbColor = if (bitPerfectEnabled) RexaColors.TextSecondary else Color.White,
                    checkedTrackColor = if (bitPerfectEnabled) RexaColors.SurfaceRaised else accent,
                    uncheckedTrackColor = RexaColors.SurfaceRaised,
                    disabledCheckedThumbColor = RexaColors.TextSecondary,
                    disabledCheckedTrackColor = RexaColors.SurfaceRaised,
                    disabledUncheckedThumbColor = RexaColors.TextSecondary,
                    disabledUncheckedTrackColor = RexaColors.SurfaceRaised,
                ),
            )
            Spacer(Modifier.width(14.dp))
            Icon(
                RexaIcons.Volume,
                contentDescription = "Volume (double-tap resets to 44%)",
                tint = RexaColors.TextSecondary,
                modifier = Modifier
                    .size(18.dp)
                    .pointerInput(Unit) { detectTapGestures(onDoubleTap = { onVolume(0.44f) }) },
            )
            Spacer(Modifier.width(6.dp))
            Slider(
                value = volume,
                onValueChange = onVolume,
                modifier = Modifier.weight(1f),
                colors = SliderDefaults.colors(
                    thumbColor = accent,
                    activeTrackColor = accent.copy(alpha = 0.9f),
                    inactiveTrackColor = RexaColors.SurfaceRaised,
                ),
            )
            Spacer(Modifier.width(6.dp))
            Text(
                text = "${(volume * 100).toInt()}%",
                color = RexaColors.TextSecondary,
                fontSize = 11.sp,
                modifier = Modifier.pointerInput(Unit) { detectTapGestures(onDoubleTap = { onVolume(0.44f) }) },
            )
        }

        Spacer(Modifier.height(8.dp))

        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = "USB DAC",
                color = RexaColors.TextPrimary,
                fontSize = 11.sp,
                fontWeight = FontWeight.Bold,
            )
            Spacer(Modifier.width(8.dp))
            Switch(
                checked = usbDacEnabled,
                onCheckedChange = onUsbDac,
                colors = SwitchDefaults.colors(
                    checkedThumbColor = Color.White,
                    checkedTrackColor = accent,
                    uncheckedTrackColor = RexaColors.SurfaceRaised,
                ),
            )
            Spacer(Modifier.width(14.dp))
            Text(
                text = "BIT-PERFECT",
                color = RexaColors.TextPrimary,
                fontSize = 11.sp,
                fontWeight = FontWeight.Bold,
            )
            Spacer(Modifier.width(8.dp))
            Switch(
                checked = bitPerfectEnabled,
                onCheckedChange = onBitPerfect,
                colors = SwitchDefaults.colors(
                    checkedThumbColor = Color.White,
                    checkedTrackColor = accent,
                    uncheckedTrackColor = RexaColors.SurfaceRaised,
                ),
            )
        }
    }
}


