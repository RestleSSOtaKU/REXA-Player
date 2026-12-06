package com.rexa.player

import android.content.Context
import android.os.Build
import android.util.Log
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

object DebugLog {
    private const val TAG = "REXA"
    private const val MAX_BYTES = 1_000_000L
    private const val DEBUG_MODEL = "2109119DG"
    private const val DEBUG_MANUFACTURER = "Xiaomi"
    private val enabled = AtomicBoolean(false)
    private val installedHandler = AtomicBoolean(false)
    private val io = Executors.newSingleThreadExecutor { r -> Thread(r, "rexa-debug-log").apply { isDaemon = true } }
    @Volatile private var file: File? = null
    @Volatile private var allowedDevice = false
    private val fmt = SimpleDateFormat("yyyy-MM-dd HH:mm:ss.SSS", Locale.US)

    fun init(context: Context, enable: Boolean = false) {
        val model = Build.MODEL
        val manufacturer = Build.MANUFACTURER
        Log.i(TAG, "debug init: model=$model manufacturer=$manufacturer sdk=${Build.VERSION.SDK_INT}")
        allowedDevice = model == DEBUG_MODEL && manufacturer == DEBUG_MANUFACTURER
        if (!allowedDevice) {
            enabled.set(false)
            return
        }
        val dir = context.getExternalFilesDir(null) ?: context.cacheDir
        file = File(dir, "rexa_debug.log")
        Log.i(TAG, "debug init: allowedDevice=$allowedDevice dir=$dir file=${file?.absolutePath}")
        enabled.set(enable)
        if (installedHandler.compareAndSet(false, true)) {
            val prev = Thread.getDefaultUncaughtExceptionHandler()
            Thread.setDefaultUncaughtExceptionHandler { t, e ->
                try { event("crash", "uncaught on ${t.name}", e) } catch (_: Exception) {}
                prev?.uncaughtException(t, e)
            }
        }
        if (enable) event("debug", "logging enabled; device=${Build.MANUFACTURER} ${Build.MODEL} sdk=${Build.VERSION.SDK_INT}")
    }

    fun setEnabled(on: Boolean, context: Context? = null) {
        if (!allowedDevice) return
        enabled.set(on)
        if (on && file == null && context != null) init(context, true)
        if (on) event("debug", "logging enabled")
        else Log.i(TAG, "debug logging disabled")
    }

    fun isEnabled(): Boolean = enabled.get() && allowedDevice
    fun allowed(): Boolean = allowedDevice
    fun file(): File? = if (allowedDevice) file else null
    fun mark(label: String) = event("MARK", label)

    fun event(tag: String, message: String, throwable: Throwable? = null) {
        val line = "${fmt.format(Date())} [${Thread.currentThread().name}] $tag: $message"
        Log.i(TAG, line, throwable)
        if (!allowedDevice || !enabled.get()) return
        val f = file ?: return
        val extra = throwable?.stackTraceToString()?.let { "\n$it" }.orEmpty()
        try {
            if (f.exists() && f.length() > MAX_BYTES) trim(f)
            f.appendText(line + extra + "\n")
        } catch (_: Exception) {
        }
    }

    fun exportText(): String {
        if (!allowedDevice) return ""
        val f = file
        val body = try { f?.takeIf { it.exists() }?.readText().orEmpty() } catch (_: Exception) { "" }
        val logcat = captureLogcat()
        return buildString {
            appendLine("REXA debug export")
            appendLine("device=${Build.MANUFACTURER} ${Build.MODEL} sdk=${Build.VERSION.SDK_INT}")
            appendLine("time=${fmt.format(Date())}")
            appendLine()
            appendLine("=== rexa_debug.log ===")
            appendLine(body.ifBlank { "(empty or logging disabled)" })
            appendLine()
            appendLine("=== logcat REXA/AndroidRuntime ===")
            appendLine(logcat.ifBlank { "(unavailable)" })
        }
    }

    private fun captureLogcat(): String = try {
        val p = Runtime.getRuntime().exec(arrayOf("logcat", "-d", "-v", "threadtime", "-t", "500", "REXA:I", "AndroidRuntime:E", "*:S"))
        p.inputStream.bufferedReader().readText().take(200_000)
    } catch (_: Exception) { "" }

    private fun trim(f: File) {
        try {
            val text = f.readText()
            val keep = text.takeLast((MAX_BYTES / 2).toInt())
            f.writeText("[trimmed]\n$keep")
        } catch (_: Exception) {
        }
    }
}
