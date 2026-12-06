@file:OptIn(ExperimentalMaterial3Api::class)

package com.rexa.player

import android.Manifest
import android.app.Activity
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbManager
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.horizontalDrag
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.offset
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChange
import androidx.compose.ui.input.pointer.util.VelocityTracker
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.IntOffset
import kotlin.math.abs
import kotlin.math.roundToInt
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

enum class SortMode(val label: String) {
    ARTIST_ALBUM("Artist / Album"),
}

enum class LibraryDensity(val label: String, val rowFontSp: Float, val subFontSp: Float, val rowPadV: Int, val rowPadH: Int, val rowGap: Int, val headerFontSp: Float, val headerSubSp: Float, val coverSize: Int) {
    COMPACT("Compact", 11f, 9f, 3, 8, 2, 10f, 9f, 30),
    COMFORTABLE("Comfortable", 13f, 11f, 10, 12, 8, 12f, 11f, 44),
    LARGE("Large", 15f, 13f, 13, 14, 10, 14f, 12f, 52),
}

class MainActivity : ComponentActivity() {
    private lateinit var store: LibraryStore
    private val usbPermissionReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val granted = intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false)
            DebugLog.event("usb_dac", "permission broadcast granted=$granted")
            UsbDacManager.onPermissionResult?.invoke(granted)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        store = LibraryStore(this)
        DebugLog.init(this, enable = true)
        DebugLog.file()?.let { NativeEngine.setDebugLogPath(it.absolutePath) }
        DebugLog.event("lifecycle", "MainActivity.onCreate")
        registerReceiver(
            usbPermissionReceiver,
            IntentFilter(UsbDacManager.ACTION_USB_PERMISSION),
            Context.RECEIVER_NOT_EXPORTED
        )
        setContent {
            val themeAccent = androidx.compose.runtime.mutableStateOf(RexaColors.Crimson)
            RexaTheme(accent = themeAccent.value) {
                RexaApp(store, onAccentChanged = { themeAccent.value = it })
            }
        }
    }

    override fun onDestroy() {
        DebugLog.event("lifecycle", "MainActivity.onDestroy")
        runCatching { unregisterReceiver(usbPermissionReceiver) }
        UsbDacManager.onPermissionResult = null
        BitPerfectManager.clear(this)
        NativeEngine.setBitPerfect(false)
        UsbDacManager.release()
        NativeEngine.stopDebugRecord()
        super.onDestroy()
    }
}

@Composable
fun RexaApp(store: LibraryStore, onAccentChanged: (Color) -> Unit = {}) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val snackbar = remember { SnackbarHostState() }

    val lifecycleOwner = LocalLifecycleOwner.current

    var tracks by remember { mutableStateOf(store.loadTracks()) }
    var current by remember { mutableStateOf<TrackItem?>(null) }
    var isPlaying by remember { mutableStateOf(false) }
    var progress by remember { mutableFloatStateOf(0f) }
    var durationSec by remember { mutableFloatStateOf(0f) }
    var sampleRate by remember { mutableIntStateOf(0) }
    var cover by remember { mutableStateOf<Bitmap?>(null) }
    var accent by remember { mutableStateOf(RexaColors.Crimson) }
    LaunchedEffect(accent) { onAccentChanged(accent) }
    var engineReady by remember { mutableStateOf(false) }

    var dspEnabled by rememberSaveable { mutableStateOf(store.loadDspEnabled()) }
    var volume by rememberSaveable { mutableFloatStateOf(store.loadVolume()) }
    var savedVolumeForBitPerfect by remember { mutableStateOf<Float?>(null) }
    var pendingUsbDacPermission by remember { mutableStateOf(false) }
    // USB DAC is never restored across launches: auto-enabling it on startup
    // would pop the permission dialog even though the user never toggled it.
    var usbDacEnabled by remember { mutableStateOf(false) }
    var bitPerfectEnabled by rememberSaveable { mutableStateOf(store.loadBitPerfectEnabled()) }
    var search by rememberSaveable { mutableStateOf(store.loadSearch()) }
    val sortModeName = SortMode.ARTIST_ALBUM.name
    var shuffle by rememberSaveable { mutableStateOf(store.loadShuffle()) }
    val shuffleHistory = remember { mutableStateListOf<String>() }
    var libraryDensityName by rememberSaveable { mutableStateOf(store.loadLibraryDensity()) }
    val sort = SortMode.ARTIST_ALBUM
    val libraryDensity = runCatching { LibraryDensity.valueOf(libraryDensityName) }.getOrDefault(LibraryDensity.COMFORTABLE)
    var message by remember { mutableStateOf<String?>(null) }
    var isScanning by remember { mutableStateOf(false) }
    var resumePrimed by remember { mutableStateOf(false) }
    var pendingResumeSec by remember { mutableFloatStateOf(store.loadLastPositionSec()) }

    var showCaptureDialog by remember { mutableStateOf(false) }
    var showDebugDialog by remember { mutableStateOf(false) }
    var debugLogging by remember { mutableStateOf(DebugLog.isEnabled()) }
    val captureRunning by CaptureService.running.collectAsState()
    val captureSupported = Build.VERSION.SDK_INT >= 29
    var debugRecording by remember { mutableStateOf(false) }
    var debugPath by remember { mutableStateOf<String?>(null) }

    fun savePlaybackState() {
        store.saveLastUri(current?.uriString)
        val sec = if (durationSec > 0f) (progress * durationSec).coerceAtLeast(0f) else pendingResumeSec
        store.saveLastPositionSec(sec)
    }

    fun enrichTracksInBackground(targets: List<TrackItem>) {
        if (targets.isEmpty()) return
        scope.launch {
            val chunks = targets.chunked(25)
            for (chunk in chunks) {
                val enriched = withContext(Dispatchers.IO) { LibraryScanner.enrichMetadata(context, chunk) }
                val byUri = enriched.associateBy { it.uriString }
                tracks = tracks.map { byUri[it.uriString] ?: it }
                store.saveTracks(tracks)
            }
        }
    }

    LaunchedEffect(Unit) {
        engineReady = withContext(Dispatchers.IO) {
            val bytes = context.assets.open("default.hrir").use { it.readBytes() }
            NativeEngine.initHrirBank(bytes)
        }
        if (!engineReady) message = "HRIR bank failed to load — DSP will be bypassed"

        val currentTracks = store.loadTracks()
        val needsEnrich = currentTracks.filter {
            it.album == "Unknown album" || it.artist == "Unknown artist" || it.durationMs <= 0L || it.discNumber <= 0
        }
        if (needsEnrich.isNotEmpty()) {
            enrichTracksInBackground(needsEnrich)
        }
    }

    LaunchedEffect(dspEnabled) {
        NativeEngine.setDspEnabled(dspEnabled)
        store.saveDspEnabled(dspEnabled)
    }
    LaunchedEffect(usbDacEnabled) {
        DebugLog.event("usb_dac", "toggle enabled=$usbDacEnabled")
        if (usbDacEnabled) {
            when (val result = UsbDacManager.enable(context)) {
                is UsbDacManager.EnableResult.Success -> {
                    DebugLog.event("usb_dac", "enable ok status=${NativeEngine.getUsbDacStatus()}")
                }
                is UsbDacManager.EnableResult.NeedsPermission -> {
                    DebugLog.event("usb_dac", "permission needed — requesting")
                    pendingUsbDacPermission = true
                    usbDacEnabled = false
                }
                is UsbDacManager.EnableResult.Failed -> {
                    DebugLog.event("usb_dac", "enable FAILED: ${result.reason}")
                    usbDacEnabled = false
                    message = result.reason
                }
            }
        } else {
            UsbDacManager.release()
        }
    }
    LaunchedEffect(bitPerfectEnabled, usbDacEnabled) {
        // USB DAC mode writes raw PCM straight to the DAC, so Android's
        // preferred-mixer bit-perfect route does not apply (the framework
        // device is detached while we own it). Use the engine-level
        // bit-perfect path there instead of forcing the toggle off.
        val nativeSupported = BitPerfectManager.isSupported() && !usbDacEnabled
        DebugLog.event("bit_perfect", "toggle enabled=$bitPerfectEnabled nativeSupported=$nativeSupported usb=$usbDacEnabled")
        val ok = if (nativeSupported) {
            val okNative = BitPerfectManager.setBitPerfect(context, bitPerfectEnabled, if (sampleRate > 0) sampleRate else 48000)
            DebugLog.event("bit_perfect", "native setBitPerfect -> $okNative")
            okNative
        } else {
            // Fallback: our own bit-perfect mode (volume ramp to 100%, bypass
            // limiter, raw post-DSP output). Volume is saved/restored so the
            // user's listening level is preserved when toggling off.
            if (bitPerfectEnabled) {
                // Keep the original listening level once — the effect re-fires
                // on USB DAC toggles, and we must not overwrite the saved
                // volume with the temporary 100%.
                if (savedVolumeForBitPerfect == null) savedVolumeForBitPerfect = volume
                volume = 1.0f
            } else if (savedVolumeForBitPerfect != null) {
                volume = savedVolumeForBitPerfect!!
                savedVolumeForBitPerfect = null
            }
            NativeEngine.setBitPerfect(bitPerfectEnabled)
            val okFallback = NativeEngine.isBitPerfect()
            DebugLog.event("bit_perfect", "fallback setBitPerfect -> $okFallback")
            okFallback
        }
        DebugLog.event("bit_perfect", "result ok=$ok enabled=$bitPerfectEnabled")
        if (!ok && bitPerfectEnabled) {
            bitPerfectEnabled = false
            if (!nativeSupported) {
                savedVolumeForBitPerfect?.let { volume = it; savedVolumeForBitPerfect = null }
                NativeEngine.setBitPerfect(false)
            }
            message = "Bit-perfect unavailable on this device"
        }
        store.saveBitPerfectEnabled(bitPerfectEnabled)
    }
    LaunchedEffect(volume) {
        NativeEngine.setVolume(volume)
        // Don't persist the temporary 100% bit-perfect volume; the real
        // listening level is restored on disable.
        if (savedVolumeForBitPerfect == null) store.saveVolume(volume)
    }
    LaunchedEffect(shuffle) { store.saveShuffle(shuffle) }
    LaunchedEffect(search) { store.saveSearch(search) }
    LaunchedEffect(Unit) { store.saveSortMode(SortMode.ARTIST_ALBUM.name) }
    LaunchedEffect(message) {
        message?.let {
            snackbar.showSnackbar(it)
            message = null
        }
    }

    fun enableUsbDac(on: Boolean) {
        // USB DAC and bit-perfect are independent: the direct USB path is
        // inherently bit-perfect, and the fallback (volume 100% + limiter
        // bypass) still applies to the samples we hand the DAC.
        usbDacEnabled = on
    }

    fun enableBitPerfect(on: Boolean) {
        if (!on) {
            BitPerfectManager.clear(context)
        }
        bitPerfectEnabled = on
    }

    fun currentIndex(): Int = tracks.indexOfFirst { it.uriString == current?.uriString }

    fun playTrack(
        track: TrackItem,
        resumeSec: Float = 0f,
        autoplay: Boolean = true,
        fromShuffleBack: Boolean = false,
    ) {
        if (shuffle && !fromShuffleBack) {
            current?.uriString?.takeIf { it != track.uriString }?.let { shuffleHistory.add(it) }
        }
        scope.launch {
            current = track
            isPlaying = false
            pendingResumeSec = resumeSec
            store.saveLastUri(track.uriString)
            message = "Calculating safe gain…"
            val path = withContext(Dispatchers.IO) {
                val cache = File(context.cacheDir, "active_track")
                synchronized(contentProviderLock) {
                    context.contentResolver.openInputStream(track.uri)?.use { input ->
                        cache.outputStream().use { output -> input.copyTo(output) }
                    }
                }
                cache.absolutePath
            }
            val sr = withContext(Dispatchers.IO) { NativeEngine.loadTrack(path) }
            if (sr <= 0) {
                DebugLog.event("playback", "decode failed: ${track.name} uri=${track.uriString}")
                message = "Could not decode ${track.name}"
                return@launch
            }
            sampleRate = sr
            durationSec = NativeEngine.getDurationSec()
            progress = if (durationSec > 0f) (resumeSec / durationSec).coerceIn(0f, 1f) else 0f
            if (resumeSec > 0f && durationSec > 0f) NativeEngine.seek(progress)
            val screenPx = context.resources.displayMetrics.widthPixels.coerceAtLeast(720)
            cover = withContext(Dispatchers.IO) { loadCover(context, track.uri, screenPx) }
            accent = coverAccent(cover)
            NativeEngine.setVolume(volume)
            NativeEngine.setDspEnabled(dspEnabled)
            NativeEngine.setPlaying(autoplay)
            isPlaying = autoplay
            if (message == "Calculating safe gain…") message = null
            DebugLog.event("playback", "play uri=${track.uriString} sr=$sr dur=${durationSec}s autoplay=$autoplay resume=$resumeSec")
            if (!autoplay) savePlaybackState()
        }
    }

    fun playRelative(offset: Int) {
        if (tracks.isEmpty()) return
        if (shuffle) {
            if (offset < 0) {
                while (shuffleHistory.isNotEmpty()) {
                    val prevUri = shuffleHistory.removeAt(shuffleHistory.lastIndex)
                    val prevTrack = tracks.firstOrNull { it.uriString == prevUri } ?: continue
                    playTrack(prevTrack, fromShuffleBack = true)
                    return
                }
                val idx = currentIndex()
                if (idx < 0) { playTrack(tracks.first()); return }
                playTrack(tracks[(idx - 1).mod(tracks.size)])
                return
            }
            val candidates = tracks.filter { it.uriString != current?.uriString }.ifEmpty { tracks }
            playTrack(candidates.random())
            return
        }
        val idx = currentIndex()
        if (idx < 0) {
            playTrack(tracks.first())
            return
        }
        val nextIdx = (idx + offset).mod(tracks.size)
        playTrack(tracks[nextIdx])
    }

    LaunchedEffect(engineReady, tracks) {
        if (!engineReady || resumePrimed) return@LaunchedEffect
        resumePrimed = true
        val lastUri = store.loadLastUri() ?: return@LaunchedEffect
        val track = tracks.firstOrNull { it.uriString == lastUri } ?: return@LaunchedEffect
        playTrack(track, resumeSec = pendingResumeSec, autoplay = false)
    }

    DisposableEffect(Unit) {
        UsbDacManager.onPermissionResult = { _granted ->
            pendingUsbDacPermission = false
            val dev = UsbDacManager.findAudioDevice(context)
            val granted = dev != null && UsbDacManager.hasPermission(context, dev)
            DebugLog.event("usb_dac", "permission verified hasPermission=$granted")
            if (granted) {
                DebugLog.event("usb_dac", "permission granted — enabling")
                usbDacEnabled = true
            } else {
                DebugLog.event("usb_dac", "permission denied")
                usbDacEnabled = false
                message = "USB permission denied"
            }
        }
        onDispose { UsbDacManager.onPermissionResult = null }
    }

    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_PAUSE || event == Lifecycle.Event.ON_STOP) {
                DebugLog.event("lifecycle", "event=$event playing=$isPlaying capture=$captureRunning uri=${current?.uriString}")
                savePlaybackState()
            } else if (event == Lifecycle.Event.ON_START || event == Lifecycle.Event.ON_RESUME) {
                DebugLog.event("lifecycle", "event=$event")
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
            savePlaybackState()
        }
    }

    LaunchedEffect(isPlaying, progress, current?.uriString) {
        if (current == null) return@LaunchedEffect
        while (true) {
            delay(2000)
            if (!isPlaying) savePlaybackState()
        }
    }

    LaunchedEffect(isPlaying, current?.uriString, captureRunning) {
        if (!isPlaying || captureRunning) return@LaunchedEffect
        while (isPlaying && !captureRunning) {
            val p = NativeEngine.getProgress()
            if (p >= 0f) progress = p
            if (NativeEngine.consumeFinished()) {
                savePlaybackState()
                playRelative(1)
                break
            }
            delay(100)
        }
    }

    val folderPicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        LibraryScanner.persistPermission(context, uri)
        scope.launch {
            isScanning = true
            try {
                val found = withContext(Dispatchers.IO) { LibraryScanner.scan(context, listOf(uri)) }
                val merged = (tracks + found).distinctBy { it.uriString }
                tracks = merged
                store.saveTracks(merged)
                store.saveRoots(store.loadRoots() + uri.toString())
                message = if (found.isEmpty()) "No supported audio found in that folder" else "Added ${found.size} tracks, reading metadata…"
                if (found.isNotEmpty()) enrichTracksInBackground(found)
            } catch (e: Exception) {
                android.util.Log.e("REXA", "folder scan failed", e)
                message = "Scan failed: ${e.message ?: e.javaClass.simpleName}"
            } finally {
                isScanning = false
            }
        }
    }

    val filesPicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        if (uris.isEmpty()) return@rememberLauncherForActivityResult
        scope.launch {
            isScanning = true
            try {
                val found = withContext(Dispatchers.IO) { LibraryScanner.scan(context, uris) }
                val merged = (tracks + found).distinctBy { it.uriString }
                tracks = merged
                store.saveTracks(merged)
                store.saveRoots(store.loadRoots() + uris.map { it.toString() })
                message = if (found.isEmpty()) "No supported audio selected" else "Added ${found.size} tracks, reading metadata…"
                if (found.isNotEmpty()) enrichTracksInBackground(found)
            } catch (e: Exception) {
                android.util.Log.e("REXA", "file scan failed", e)
                message = "Scan failed: ${e.message ?: e.javaClass.simpleName}"
            } finally {
                isScanning = false
            }
        }
    }

    val permissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions(),
    ) { grants ->
        val ok = if (Build.VERSION.SDK_INT >= 33) {
            grants.values.all { it }
        } else {
            grants[Manifest.permission.RECORD_AUDIO] == true
        }
        if (ok) showCaptureDialog = true else message = "Microphone/notification permission is required for capture"
    }

    val consentLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) { result ->
        if (result.resultCode == Activity.RESULT_OK && result.data != null) {
            DebugLog.event("capture", "consent granted, starting capture sr=${if (sampleRate > 0) sampleRate else 48_000}")
            CaptureService.start(context, result.data!!, if (sampleRate > 0) sampleRate else 48_000)
            isPlaying = false
            NativeEngine.setPlaying(false)
            message = "Capturing supported apps. Mute the source app to avoid double audio."
        } else {
            DebugLog.event("capture", "consent cancelled result=${result.resultCode}")
            message = "Capture consent cancelled"
        }
    }

    fun requestCapture() {
        if (!captureSupported) {
            message = "App-audio capture requires Android 10 or newer"
            return
        }
        if (captureRunning) {
            CaptureService.stop(context)
            return
        }
        val permissions = mutableListOf(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= 33) permissions.add(Manifest.permission.POST_NOTIFICATIONS)
        val missing = permissions.filter {
            ContextCompat.checkSelfPermission(context, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isEmpty()) showCaptureDialog = true else permissionLauncher.launch(missing.toTypedArray())
    }

    fun toggleDebugRecord() {
        if (debugRecording) {
            NativeEngine.stopDebugRecord()
            debugRecording = false
            message = "Debug output saved: ${debugPath?.let { File(it).name } ?: "unknown"}"
        } else {
            val dir = context.getExternalFilesDir(null) ?: context.cacheDir
            val path = File(dir, "rexa_output_debug_${System.currentTimeMillis()}.wav").absolutePath
            debugRecording = NativeEngine.startDebugRecord(path)
            debugPath = if (debugRecording) path else null
            message = if (debugRecording) {
                "Recording post-DSP output to ${File(path).name}"
            } else {
                "Debug recorder could not start"
            }
        }
    }

    val visibleTracks = remember(tracks, search) {
        val query = search.trim().lowercase()
        val filtered = if (query.isBlank()) {
            tracks
        } else {
            tracks.filter {
                it.name.lowercase().contains(query) ||
                    it.artist.lowercase().contains(query) ||
                    it.album.lowercase().contains(query)
            }
        }
        filtered.sortedWith(
            compareBy<TrackItem> { it.artist.lowercase() }
                .thenBy { it.album.lowercase() }
                .thenBy { if (it.discNumber > 0) it.discNumber else Int.MAX_VALUE }
                .thenBy { if (it.trackNumber > 0) it.trackNumber else Int.MAX_VALUE }
                .thenBy { it.name.lowercase() },
        )
    }

    if (showCaptureDialog) {
        AlertDialog(
            onDismissRequest = { showCaptureDialog = false },
            containerColor = RexaColors.SurfaceRaised,
            titleContentColor = RexaColors.TextPrimary,
            textContentColor = RexaColors.TextSecondary,
            title = { Text("Capture supported apps") },
            text = {
                Text(
                    "Android can capture media/game/unknown audio from apps that allow it. " +
                        "This is a copy: the source app keeps playing, so mute it inside that app " +
                        "to hear only REXA's processed output. REXA cannot silence other apps.",
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    showCaptureDialog = false
                    val manager = context.getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
                    consentLauncher.launch(manager.createScreenCaptureIntent())
                }) { Text("Continue", color = accent) }
            },
            dismissButton = {
                TextButton(onClick = { showCaptureDialog = false }) { Text("Cancel", color = RexaColors.TextSecondary) }
            },
        )
    }

    if (showDebugDialog && DebugLog.allowed()) {
        DebugDialog(
            accent = accent,
            enabled = debugLogging,
            logFile = DebugLog.file()?.absolutePath,
            onEnabled = { on -> debugLogging = on; DebugLog.setEnabled(on, context) },
            onMark = { label -> DebugLog.mark(label); message = "Marked: $label" },
            onExport = { DebugLog.exportText() },
            onDismiss = { showDebugDialog = false },
        )
    }

    fun rescanLibrary() {
        scope.launch {
            val roots = store.loadRoots().map { android.net.Uri.parse(it) }
            if (roots.isEmpty()) {
                message = "No saved folders to rescan"
                return@launch
            }
            isScanning = true
            try {
                val found = withContext(Dispatchers.IO) { LibraryScanner.scan(context, roots) }
                tracks = found
                store.saveTracks(found)
                message = "Scanned ${found.size} tracks, reading metadata…"
                enrichTracksInBackground(found)
            } catch (e: Exception) {
                android.util.Log.e("REXA", "rescan failed", e)
                message = "Rescan failed: ${e.message ?: e.javaClass.simpleName}"
            } finally {
                isScanning = false
            }
        }
    }

    fun removeTracks(toRemove: List<TrackItem>) {
        if (toRemove.isEmpty()) return
        val removedUris = toRemove.map { it.uriString }.toSet()
        tracks = tracks.filterNot { it.uriString in removedUris }
        store.saveTracks(tracks)
        if (current?.uriString in removedUris) {
            NativeEngine.setPlaying(false)
            isPlaying = false
            current = null
            progress = 0f
            durationSec = 0f
            cover = null
            accent = RexaColors.Crimson
            store.saveLastUri(null)
            store.saveLastPositionSec(0f)
        }
        message = if (toRemove.size == 1) "Removed from library" else "Removed ${toRemove.size} tracks"
    }

    val drawerOffset = remember { Animatable(-1f) } // -1 closed, 0 open
    val scope2 = rememberCoroutineScope()
    BackHandler(enabled = drawerOffset.value > -0.99f) {
        scope2.launch { drawerOffset.animateTo(-1f, tween(180)) }
    }

    Box(
        Modifier
            .fillMaxSize()
            .pointerInput(Unit) {
                val bottomBarGuard = with(density) { 190.dp.toPx() }
                awaitEachGesture {
                    val down = awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
                    if (drawerOffset.value > -0.99f) return@awaitEachGesture
                    if (down.position.y > size.height - bottomBarGuard) return@awaitEachGesture
                    val tracker = VelocityTracker()
                    tracker.addPosition(down.uptimeMillis, down.position)
                    var dragging = false
                    var totalDx = 0f
                    horizontalDrag(down.id) { change ->
                        val dx = change.positionChange().x
                        val dy = change.positionChange().y
                        totalDx += dx
                        if (!dragging) {
                            if (abs(dx) < abs(dy) && abs(dy) > 6f) return@horizontalDrag
                            if (dx > 8f) dragging = true else return@horizontalDrag
                        }
                        tracker.addPosition(change.uptimeMillis, change.position)
                        val w = size.width.toFloat().coerceAtLeast(1f)
                        scope2.launch { drawerOffset.snapTo((drawerOffset.value + dx / w).coerceIn(-1f, 0f)) }
                        if (dragging) change.consume()
                    }
                    if (dragging) {
                        val velocity = tracker.calculateVelocity().x
                        val open = velocity > 100f || drawerOffset.value > -0.75f || totalDx > size.width * 0.05f
                        scope2.launch { drawerOffset.animateTo(if (open) 0f else -1f, tween(if (open) 160 else 130)) }
                    }
                }
            },
    ) {
        val accentBg = androidx.compose.ui.graphics.lerp(RexaColors.Midnight, accent, 0.08f)
        Scaffold(
            snackbarHost = {
                SnackbarHost(snackbar) { data ->
                    androidx.compose.material3.Snackbar(
                        snackbarData = data,
                        containerColor = RexaColors.SurfaceRaised,
                        contentColor = RexaColors.TextPrimary,
                        actionColor = accent,
                    )
                }
            },
            containerColor = accentBg,
            topBar = {
                TopAppBar(
                    title = {
                        androidx.compose.foundation.layout.Column {
                            Text(
                                text = "REXA",
                                color = RexaColors.TextPrimary,
                                fontSize = 17.sp,
                                fontWeight = FontWeight.Bold,
                            )
                            Text(
                                text = "ANECHOIC ENGINE",
                                color = accent.copy(alpha = 0.9f),
                                fontSize = 8.sp,
                                letterSpacing = 1.2.sp,
                            )
                        }
                    },
                    navigationIcon = {
                        IconButton(onClick = { scope2.launch { drawerOffset.animateTo(0f, tween(180)) } }) {
                            Icon(RexaIcons.Menu, contentDescription = "Library", tint = accent.copy(alpha = 0.9f))
                        }
                    },
                    actions = {
                        if (DebugLog.allowed()) {
                            TextButton(onClick = { DebugLog.mark("ui tap"); showDebugDialog = true }) {
                                Text(
                                    text = "DBG",
                                    color = if (debugLogging) accent else RexaColors.TextSecondary,
                                    fontSize = 10.sp,
                                    fontWeight = FontWeight.Bold,
                                )
                            }
                        }
                        TextButton(onClick = { toggleDebugRecord() }) {
                            Text(
                                text = if (debugRecording) "REC ●" else "REC",
                                color = if (debugRecording) accent else RexaColors.TextSecondary,
                                fontSize = 10.sp,
                                fontWeight = FontWeight.Bold,
                            )
                        }
                        TextButton(
                            onClick = { requestCapture() },
                            enabled = captureSupported,
                        ) {
                            Text(
                                text = if (captureRunning) "LIVE" else "CAPTURE",
                                color = if (captureRunning) accent else RexaColors.TextSecondary,
                                fontSize = 10.sp,
                                fontWeight = FontWeight.Bold,
                            )
                        }
                    },
                    colors = TopAppBarDefaults.topAppBarColors(
                        containerColor = androidx.compose.ui.graphics.lerp(RexaColors.Midnight, accent, 0.10f),
                    ),
                )
            },
            bottomBar = {
                PlaybackBar(
                    modifier = Modifier.background(accentBg),
                    track = current,
                    isPlaying = isPlaying,
                    progress = progress,
                    durationSec = durationSec,
                    volume = volume,
                    dspEnabled = dspEnabled,
                    usbDacEnabled = usbDacEnabled,
                    bitPerfectEnabled = bitPerfectEnabled,
                    shuffle = shuffle,
                    captureRunning = captureRunning,
                    accent = accent,
                    onTogglePlay = {
                        if (current == null) {
                            message = "Open the library and pick a track first"
                        } else {
                            val next = !isPlaying
                            NativeEngine.setPlaying(next)
                            isPlaying = next
                            savePlaybackState()
                        }
                    },
                    onPrev = { playRelative(-1) },
                    onNext = { playRelative(1) },
                    onSeek = {
                        progress = it
                        NativeEngine.seek(it)
                        savePlaybackState()
                    },
                    onVolume = { volume = it },
                    onDsp = { dspEnabled = it },
                    onUsbDac = { enableUsbDac(it) },
                    onBitPerfect = { enableBitPerfect(it) },
                    onShuffle = { shuffle = it },
                )
            },
        ) { padding ->
            PlayerScreen(
                modifier = Modifier.padding(padding),
                track = current,
                cover = cover,
                accent = accent,
                artist = current?.artist.orEmpty(),
                sampleRate = sampleRate,
                engineReady = engineReady,
                dspEnabled = dspEnabled,
                usbDacEnabled = usbDacEnabled,
                bitPerfectEnabled = bitPerfectEnabled,
                captureRunning = captureRunning,
            )
        }

        val drawerVisible = drawerOffset.value > -0.999f
        val screenWidthPx = with(LocalDensity.current) { LocalConfiguration.current.screenWidthDp.dp.roundToPx() }
        // Always composed to avoid first-open composition lag; offscreen when closed.
        Box(Modifier.fillMaxSize()) {
            Box(
                Modifier
                    .fillMaxSize()
                    .background(RexaColors.Midnight.copy(alpha = (0.45f * (1f + drawerOffset.value)).coerceIn(0f, 0.45f)))
                    .then(if (drawerVisible) Modifier.clickable { scope2.launch { drawerOffset.animateTo(-1f, tween(160)) } } else Modifier),
            )
            Box(
                Modifier
                    .fillMaxWidth()
                    .fillMaxHeight()
                    .offset { IntOffset((drawerOffset.value * screenWidthPx).roundToInt(), 0) }
                    .background(RexaColors.Surface)
                    .then(
                        if (drawerVisible) Modifier.pointerInput(Unit) {
                            awaitEachGesture {
                                val down = awaitFirstDown(requireUnconsumed = false)
                                val tracker = VelocityTracker()
                                tracker.addPosition(down.uptimeMillis, down.position)
                                var totalDx = 0f
                                var dragging = false
                                horizontalDrag(down.id) { change ->
                                    val dx = change.positionChange().x
                                    val dy = change.positionChange().y
                                    totalDx += dx
                                    if (!dragging) {
                                        if (abs(dx) < abs(dy) && abs(dy) > 6f) return@horizontalDrag
                                        if (abs(dx) > 4f) dragging = true else return@horizontalDrag
                                    }
                                    tracker.addPosition(change.uptimeMillis, change.position)
                                    val w = size.width.toFloat().coerceAtLeast(1f)
                                    scope2.launch { drawerOffset.snapTo((drawerOffset.value + dx / w).coerceIn(-1f, 0f)) }
                                    if (dragging) change.consume()
                                }
                                if (dragging) {
                                    val velocity = tracker.calculateVelocity().x
                                    val close = velocity < -200f || drawerOffset.value < -0.45f || totalDx < -size.width * 0.08f
                                    scope2.launch { drawerOffset.animateTo(if (close) -1f else 0f, tween(if (close) 140 else 160)) }
                                }
                            }
                        } else Modifier,
                    ),
            ) {
                LibraryScreen(
                    tracks = tracks,
                    visibleTracks = visibleTracks,
                    activeUri = current?.uriString,
                    search = search,
                    onSearch = { search = it },
                    sort = sort,
                    isScanning = isScanning,
                    accent = accent,
                    density = libraryDensity,
                    onDensity = { libraryDensityName = it.name; store.saveLibraryDensity(it.name) },
                    onFolder = { folderPicker.launch(null) },
                    onFiles = { filesPicker.launch(arrayOf("audio/*")) },
                    onRescan = { rescanLibrary() },
                    onRemove = { removeTracks(it) },
                    onPlay = { track ->
                        playTrack(track)
                        scope2.launch { drawerOffset.animateTo(-1f, tween(160)) }
                    },
                    onClose = { scope2.launch { drawerOffset.animateTo(-1f, tween(160)) } },
                )
            }
        }
    }
}
