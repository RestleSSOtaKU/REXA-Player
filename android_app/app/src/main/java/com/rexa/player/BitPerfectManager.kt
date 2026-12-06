package com.rexa.player

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioMixerAttributes
import android.os.Build

/**
 * Android 14 (API 34) native bit-perfect path via the public AudioManager API.
 *
 * Queries the USB DAC for supported mixer attributes, picks one with
 * MIXER_BEHAVIOR_BIT_PERFECT (matching our 48 kHz stereo PCM output when
 * possible), and sets it as the preferred mixer attribute for USAGE_MEDIA.
 *
 * This is a best-effort enhancement: bit-perfect is only available on AIDL
 * Audio HAL implementations that advertise it, and only for USB devices.
 * When unavailable (API < 34, no USB device, or no bit-perfect entry) the
 * caller should fall back to the normal output path.
 */
object BitPerfectManager {

    const val TAG = "BitPerfect"

    fun isSupported(): Boolean = Build.VERSION.SDK_INT >= 34

    /** Returns the connected USB audio output device, or null if none. */
    fun findUsbAudioDevice(context: Context): AudioDeviceInfo? {
        if (!isSupported()) return null
        val am = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return null
        return am.getDevices(AudioManager.GET_DEVICES_OUTPUTS)
            .firstOrNull { it.type == AudioDeviceInfo.TYPE_USB_DEVICE }
    }

    /**
     * Enables (or clears) the native bit-perfect path for the USB DAC.
     * Returns true on success. On failure the normal path stays in effect.
     */
    fun setBitPerfect(context: Context, enabled: Boolean, sampleRate: Int = 48000): Boolean {
        if (!isSupported()) {
            DebugLog.event(TAG, "API ${Build.VERSION.SDK_INT} < 34 — bit-perfect unavailable")
            return false
        }
        val am = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return false
        val device = findUsbAudioDevice(context)
        if (device == null) {
            DebugLog.event(TAG, "no USB audio device — bit-perfect unavailable")
            return false
        }
        val attrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_MEDIA)
            .build()

        if (!enabled) {
            return runCatching {
                am.clearPreferredMixerAttributes(attrs, device)
            }.getOrDefault(false)
        }

        val supported = runCatching { am.getSupportedMixerAttributes(device) }.getOrElse {
            DebugLog.event(TAG, "getSupportedMixerAttributes failed: ${it.message}")
            return false
        }
        if (supported.isEmpty()) {
            DebugLog.event(TAG, "device reports no supported mixer attributes")
            return false
        }

        val match = supported.firstOrNull {
            it.mixerBehavior == AudioMixerAttributes.MIXER_BEHAVIOR_BIT_PERFECT &&
                it.format.sampleRate == sampleRate &&
                it.format.channelMask == AudioFormat.CHANNEL_OUT_STEREO
        } ?: supported.firstOrNull {
            it.mixerBehavior == AudioMixerAttributes.MIXER_BEHAVIOR_BIT_PERFECT
        } ?: run {
            DebugLog.event(TAG, "no MIXER_BEHAVIOR_BIT_PERFECT support on this device")
            return false
        }

        val attributes = AudioMixerAttributes.Builder(match.format)
            .setMixerBehavior(AudioMixerAttributes.MIXER_BEHAVIOR_BIT_PERFECT)
            .build()

        val ok = runCatching {
            am.setPreferredMixerAttributes(attrs, device, attributes)
        }.getOrElse {
            DebugLog.event(TAG, "setPreferredMixerAttributes failed: ${it.message}")
            false
        }
        DebugLog.event(TAG, "setBitPerfect($enabled) ok=$ok format=${match.format}")
        return ok
    }

    /** Clears any previously set preferred mixer attributes (safe to call anytime). */
    fun clear(context: Context) {
        setBitPerfect(context, false)
    }
}
