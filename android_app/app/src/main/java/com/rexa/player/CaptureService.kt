package com.rexa.player

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioPlaybackCaptureConfiguration
import android.media.AudioRecord
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.IBinder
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
    private var readerThread: Thread? = null
    @Volatile private var stopped = false
    private var captureStarted = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopCapture()
            return START_NOT_STICKY
        }
        startForeground(NOTIFICATION_ID, buildNotification())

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
        val manager = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        @Suppress("DEPRECATION")
        val mediaProjection = manager.getMediaProjection(Activity.RESULT_OK, resultData)
            ?: throw IllegalStateException("MediaProjection consent was not granted")

        val config = AudioPlaybackCaptureConfiguration.Builder(mediaProjection)
            .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
            .addMatchingUsage(AudioAttributes.USAGE_GAME)
            .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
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
        if (minBytes <= 0) throw IllegalStateException("Unsupported capture sample rate: $sampleRate")
        val bufferFrames = maxOf(2048, minBytes / 4)
        val bufferBytes = maxOf(minBytes, bufferFrames * 4)

        val record = AudioRecord.Builder()
            .setAudioFormat(format)
            .setAudioPlaybackCaptureConfig(config)
            .setBufferSizeInBytes(bufferBytes)
            .build()
        if (record.state != AudioRecord.STATE_INITIALIZED) {
            record.release()
            throw IllegalStateException("AudioPlaybackCapture could not initialize")
        }
        if (!NativeEngine.startCapture(sampleRate)) {
            record.release()
            mediaProjection.stop()
            throw IllegalStateException("Native DSP could not start at $sampleRate Hz")
        }

        projection = mediaProjection
        audioRecord = record
        stopped = false
        captureStarted = true
        _running.value = true
        record.startRecording()

        val pcm = ShortArray(bufferFrames * 2)
        readerThread = Thread({
            while (!stopped) {
                val read = record.read(pcm, 0, pcm.size)
                if (read <= 0) {
                    if (read < 0) break
                    continue
                }
                NativeEngine.pushCapturePcm(pcm, read / 2)
            }
        }, "rexa-capture-reader").apply { start() }
    }

    private fun stopCapture() {
        stopped = true
        readerThread?.interrupt()
        readerThread = null

        audioRecord?.let { record ->
            if (record.recordingState == AudioRecord.RECORDSTATE_RECORDING) {
                runCatching { record.stop() }
            }
            runCatching { record.release() }
        }
        audioRecord = null
        projection?.let { runCatching { it.stop() } }
        projection = null

        if (captureStarted) {
            NativeEngine.stopCapture()
            captureStarted = false
            _running.value = false
        }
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
        return Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_rexa)
            .setContentTitle("REXA is processing audio")
            .setContentText("Supported apps only. Mute the source app to avoid double audio.")
            .setOngoing(true)
            .setCategory(Notification.CATEGORY_SERVICE)
            .build()
    }

    override fun onDestroy() {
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
