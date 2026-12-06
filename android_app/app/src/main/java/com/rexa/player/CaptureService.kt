package com.rexa.player

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.provider.Settings
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioPlaybackCaptureConfiguration
import android.media.AudioRecord
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.Process
import android.util.Log
import androidx.core.content.ContextCompat
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/**
 * Limited capture of apps that allow AudioPlaybackCapture. This is not a system
 * tap: it captures a copy of USAGE_MEDIA/GAME/UNKNOWN playback and the source
 * app keeps playing, so the UI tells the user to mute the source app.
 */
class CaptureService : Service() {
    companion object {
        const val ACTION_START = "com.rexa.player.capture.START"
        const val ACTION_STOP = "com.rexa.player.capture.STOP"
        const val EXTRA_RESULT_DATA = "result_data"
        const val EXTRA_SAMPLE_RATE = "sample_rate"

        private const val CHANNEL_ID = "rexa_capture"
        private const val NOTIFICATION_ID = 9137

        private val _running = MutableStateFlow(false)
        val running: StateFlow<Boolean> = _running

        fun start(context: Context, resultData: Intent, sampleRate: Int) {
            val intent = Intent(context, CaptureService::class.java).apply {
                action = ACTION_START
                putExtra(EXTRA_RESULT_DATA, resultData)
                putExtra(EXTRA_SAMPLE_RATE, sampleRate)
            }
            ContextCompat.startForegroundService(context, intent)
        }

        fun stop(context: Context) {
            runCatching {
                context.startService(Intent(context, CaptureService::class.java).apply {
                    action = ACTION_STOP
                })
            }
        }
    }

    private var audioRecord: AudioRecord? = null
    private var projection: MediaProjection? = null
    private var projectionCallback: MediaProjection.Callback? = null
    private var readerThread: Thread? = null
    @Volatile private var stopped = false
    @Volatile private var recreateRecorder = false
    private var captureStarted = false
    private var captureSampleRate = 48_000
    private var captureBufferFrames = 2048
    private val mainHandler = Handler(Looper.getMainLooper())

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            DebugLog.event("capture", "ACTION_STOP")
            stopCapture()
            return START_NOT_STICKY
        }
        startForeground(NOTIFICATION_ID, buildNotification())
        DebugLog.event("capture", "onStartCommand action=${intent?.action} sr=${intent?.getIntExtra(EXTRA_SAMPLE_RATE, 0)}")

        if (Build.VERSION.SDK_INT < 29) {
            stopCapture()
            return START_NOT_STICKY
        }
        val resultData = intent?.getParcelableExtraCompat(EXTRA_RESULT_DATA)
        if (resultData == null) {
            stopCapture()
            return START_NOT_STICKY
        }

        try {
            setupCapture(resultData, intent.getIntExtra(EXTRA_SAMPLE_RATE, 48_000))
        } catch (error: Exception) {
            error.printStackTrace()
            stopCapture()
        }
        return START_STICKY
    }

    private fun setupCapture(resultData: Intent, requestedRate: Int) {
        val sampleRate = if (requestedRate in 8_000..192_000) requestedRate else 48_000
        captureSampleRate = sampleRate
        val manager = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        @Suppress("DEPRECATION")
        val mediaProjection = manager.getMediaProjection(Activity.RESULT_OK, resultData)
            ?: throw IllegalStateException("MediaProjection consent was not granted")

        val minBytes = AudioRecord.getMinBufferSize(
            sampleRate,
            AudioFormat.CHANNEL_IN_STEREO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBytes <= 0) throw IllegalStateException("Unsupported capture sample rate: $sampleRate")
        captureBufferFrames = maxOf(2048, minBytes / 4)

        if (!NativeEngine.startCapture(sampleRate)) {
            mediaProjection.stop()
            throw IllegalStateException("Native DSP could not start at $sampleRate Hz")
        }

        projection = mediaProjection
        val callback = object : MediaProjection.Callback() {
            override fun onStop() {
                DebugLog.event("capture", "MediaProjection.onStop by system/user")
                mainHandler.post { stopCapture() }
            }
        }
        projectionCallback = callback
        mediaProjection.registerCallback(callback, mainHandler)

        captureStarted = true
        stopped = false
        recreateRecorder = false
        _running.value = true
        DebugLog.event("capture", "started sr=$sampleRate bufFrames=$captureBufferFrames")

        val pcm = ShortArray(captureBufferFrames * 2)
        readerThread = Thread({
            var consecutiveErrors = 0
            while (!stopped) {
                if (recreateRecorder || audioRecord == null) {
                    releaseAudioRecord()
                    if (stopped || projection == null) break
                    val record = createAudioRecord(mediaProjection, sampleRate, captureBufferFrames)
                    if (record == null) {
                        consecutiveErrors++
                        if (consecutiveErrors >= 8) break
                        Thread.sleep(250)
                        continue
                    }
                    audioRecord = record
                    recreateRecorder = false
                    consecutiveErrors = 0
                    try {
                        record.startRecording()
                    } catch (e: Exception) {
                        DebugLog.event("capture", "AudioRecord start failed, recreating", e)
                        recreateRecorder = true
                        continue
                    }
                }

                val record = audioRecord ?: continue
                val read = try {
                    record.read(pcm, 0, pcm.size)
                } catch (e: Exception) {
                    Log.w("REXA", "AudioRecord read exception", e)
                    recreateRecorder = true
                    continue
                }
                if (read > 0) {
                    NativeEngine.pushCapturePcm(pcm, read / 2)
                    consecutiveErrors = 0
                } else if (read == 0) {
                    continue
                } else {
                    DebugLog.event("capture", "AudioRecord read error $read, recreating", null)
                    recreateRecorder = true
                    consecutiveErrors++
                    if (consecutiveErrors >= 8) break
                    Thread.sleep(100)
                }
            }
            if (!stopped) mainHandler.post { stopCapture() }
        }, "rexa-capture-reader").apply { start() }
    }

    private fun createAudioRecord(
        mediaProjection: MediaProjection,
        sampleRate: Int,
        bufferFrames: Int,
    ): AudioRecord? {
        val config = AudioPlaybackCaptureConfiguration.Builder(mediaProjection)
            .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
            .addMatchingUsage(AudioAttributes.USAGE_GAME)
            .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
            .excludeUid(Process.myUid())
            .build()
        val format = AudioFormat.Builder()
            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
            .setChannelMask(AudioFormat.CHANNEL_IN_STEREO)
            .setSampleRate(sampleRate)
            .build()
        val minBytes = AudioRecord.getMinBufferSize(
            sampleRate,
            AudioFormat.CHANNEL_IN_STEREO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBytes <= 0) return null
        val bufferBytes = maxOf(minBytes, bufferFrames * 4)
        val record = AudioRecord.Builder()
            .setAudioFormat(format)
            .setAudioPlaybackCaptureConfig(config)
            .setBufferSizeInBytes(bufferBytes)
            .build()
        if (record.state != AudioRecord.STATE_INITIALIZED) {
            runCatching { record.release() }
            return null
        }
        return record
    }

    private fun releaseAudioRecord() {
        val record = audioRecord ?: return
        audioRecord = null
        if (record.recordingState == AudioRecord.RECORDSTATE_RECORDING) {
            runCatching { record.stop() }
        }
        runCatching { record.release() }
    }

    private fun stopCapture() {
        if (stopped && !captureStarted && audioRecord == null && projection == null) {
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return
        }
        stopped = true
        readerThread?.interrupt()
        readerThread = null

        releaseAudioRecord()

        projection?.let { proj ->
            projectionCallback?.let { cb -> runCatching { proj.unregisterCallback(cb) } }
            runCatching { proj.stop() }
        }
        projectionCallback = null
        projection = null

        if (captureStarted) {
            NativeEngine.stopCapture()
            captureStarted = false
        }
        _running.value = false
        DebugLog.event("capture", "stopped")
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun buildNotification(): Notification {
        if (Build.VERSION.SDK_INT >= 26) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "REXA audio capture",
                NotificationManager.IMPORTANCE_LOW,
            )
            getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
        }
        val soundIntent = Intent(Settings.ACTION_SOUND_SETTINGS)
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or if (Build.VERSION.SDK_INT >= 23) PendingIntent.FLAG_IMMUTABLE else 0
        val soundPending = PendingIntent.getActivity(this, 1, soundIntent, flags)
        val stopIntent = Intent(this, CaptureService::class.java).apply { action = ACTION_STOP }
        val stopPending = PendingIntent.getService(this, 2, stopIntent, flags)
        val builder = if (Build.VERSION.SDK_INT >= 26) {
            Notification.Builder(this, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION") Notification.Builder(this)
        }
        return builder
            .setSmallIcon(R.drawable.ic_stat_rexa)
            .setContentTitle("REXA is processing audio")
            .setContentText("Mute the source app in system volume/mixer to avoid double audio.")
            .setStyle(Notification.BigTextStyle().bigText(
                "REXA captures a copy of supported app audio. The source app keeps playing, so mute/lower it in system volume or MIUI per-app volume to hear only REXA."
            ))
            .setContentIntent(soundPending)
            .addAction(Notification.Action.Builder(null, "Sound settings", soundPending).build())
            .addAction(Notification.Action.Builder(null, "Stop capture", stopPending).build())
            .setOngoing(true)
            .setCategory(Notification.CATEGORY_SERVICE)
            .build()
    }

    override fun onDestroy() {
        DebugLog.event("capture", "onDestroy captureStarted=$captureStarted stopped=$stopped")
        if (captureStarted) stopCapture()
        super.onDestroy()
    }
}

@Suppress("DEPRECATION")
private fun Intent.getParcelableExtraCompat(key: String): Intent? =
    if (Build.VERSION.SDK_INT >= 33) {
        getParcelableExtra(key, Intent::class.java)
    } else {
        getParcelableExtra(key)
    }
