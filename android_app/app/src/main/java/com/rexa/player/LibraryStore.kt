package com.rexa.player

import android.content.Context
import android.content.Intent
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import androidx.documentfile.provider.DocumentFile
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

data class TrackItem(
    val uriString: String,
    val name: String,
    val artist: String,
    val album: String,
    val durationMs: Long,
    val sizeBytes: Long,
    val dateAdded: Long,
    val trackNumber: Int = 0,
    val discNumber: Int = 0,
) {
    val uri: Uri get() = Uri.parse(uriString)

    fun toJson(): JSONObject = JSONObject().apply {
        put("uri", uriString)
        put("name", name)
        put("artist", artist)
        put("album", album)
        put("durationMs", durationMs)
        put("sizeBytes", sizeBytes)
        put("dateAdded", dateAdded)
        put("trackNumber", trackNumber)
        put("discNumber", discNumber)
    }

    companion object {
        fun fromJson(json: JSONObject) = TrackItem(
            uriString = json.optString("uri"),
            name = json.optString("name", "Unknown track"),
            artist = json.optString("artist", "Unknown artist"),
            album = json.optString("album", "Unknown album"),
            durationMs = json.optLong("durationMs"),
            sizeBytes = json.optLong("sizeBytes"),
            dateAdded = json.optLong("dateAdded"),
            trackNumber = json.optInt("trackNumber", 0),
            discNumber = json.optInt("discNumber", 0),
        )
    }
}

class LibraryStore(context: Context) {
    private val prefs = context.getSharedPreferences("rexa_library", Context.MODE_PRIVATE)

    fun loadRoots(): Set<String> = prefs.getStringSet("roots", emptySet()) ?: emptySet()

    fun saveRoots(roots: Set<String>) {
        prefs.edit().putStringSet("roots", roots).apply()
    }

    fun loadTracks(): List<TrackItem> {
        val array = JSONArray(prefs.getString("tracks", "[]") ?: "[]")
        return (0 until array.length()).mapNotNull { index ->
            runCatching { TrackItem.fromJson(array.getJSONObject(index)) }.getOrNull()
        }.filter { it.uriString.isNotBlank() }
    }

    fun saveTracks(tracks: List<TrackItem>) {
        val array = JSONArray()
        tracks.forEach { array.put(it.toJson()) }
        prefs.edit().putString("tracks", array.toString()).apply()
    }

    fun loadVolume(): Float = prefs.getFloat("volume", 0.44f).coerceIn(0f, 1f)
    fun saveVolume(volume: Float) = prefs.edit().putFloat("volume", volume.coerceIn(0f, 1f)).apply()

    fun loadDspEnabled(): Boolean = prefs.getBoolean("dspEnabled", true)
    fun saveDspEnabled(enabled: Boolean) = prefs.edit().putBoolean("dspEnabled", enabled).apply()

    fun loadUsbDacEnabled(): Boolean = prefs.getBoolean("usbDacEnabled", false)
    fun saveUsbDacEnabled(enabled: Boolean) = prefs.edit().putBoolean("usbDacEnabled", enabled).apply()

    fun loadBitPerfectEnabled(): Boolean = prefs.getBoolean("bitPerfectEnabled", false)
    fun saveBitPerfectEnabled(enabled: Boolean) = prefs.edit().putBoolean("bitPerfectEnabled", enabled).apply()

    fun loadShuffle(): Boolean = prefs.getBoolean("shuffle", false)
    fun saveShuffle(enabled: Boolean) = prefs.edit().putBoolean("shuffle", enabled).apply()

    fun loadSortMode(): String = SortMode.ARTIST_ALBUM.name
    fun saveSortMode(mode: String) = prefs.edit().putString("sortMode", SortMode.ARTIST_ALBUM.name).apply()

    fun loadSearch(): String = prefs.getString("search", "") ?: ""
    fun saveSearch(query: String) = prefs.edit().putString("search", query).apply()

    fun loadLastUri(): String? = prefs.getString("lastUri", null)?.takeIf { it.isNotBlank() }
    fun saveLastUri(uri: String?) = prefs.edit().putString("lastUri", uri ?: "").apply()

    fun loadLastPositionSec(): Float = prefs.getFloat("lastPosSec", 0f).coerceAtLeast(0f)
    fun saveLastPositionSec(sec: Float) = prefs.edit().putFloat("lastPosSec", sec.coerceAtLeast(0f)).apply()

    fun loadLibraryDensity(): String = prefs.getString("libraryDensity", LibraryDensity.COMFORTABLE.name) ?: LibraryDensity.COMFORTABLE.name
    fun saveLibraryDensity(name: String) = prefs.edit().putString("libraryDensity", name).apply()
}

object LibraryScanner {
    private val audioExtensions = setOf("flac", "wav", "mp3", "m4a", "ogg", "opus", "aac", "aiff", "alac")

    fun persistPermission(context: Context, uri: Uri) {
        runCatching {
            context.contentResolver.takePersistableUriPermission(
                uri,
                Intent.FLAG_GRANT_READ_URI_PERMISSION,
            )
        }
    }

    suspend fun scan(context: Context, uris: List<Uri>): List<TrackItem> = withContext(Dispatchers.IO) {
        val result = LinkedHashMap<String, TrackItem>()
        uris.forEach { uri ->
            persistPermission(context, uri)
            scanUri(context, uri, result)
        }
        result.values.toList()
    }

    private fun scanUri(context: Context, uri: Uri, result: LinkedHashMap<String, TrackItem>) {
        val docId = runCatching { DocumentsContract.getTreeDocumentId(uri) }.getOrNull()
        if (docId != null) {
            scanTree(context, uri, docId, 0, result)
            return
        }
        val single = DocumentFile.fromSingleUri(context, uri) ?: return
        if (single.isDirectory) {
            scanDocumentFile(context, single, 0, result)
        } else if (single.isFile && isAudio(single.name)) {
            val item = readTrack(context, single.uri, single.name ?: "Unknown track", single.lastModified())
            result.putIfAbsent(item.uriString, item)
        }
    }

    private fun scanTree(
        context: Context,
        treeUri: Uri,
        documentId: String,
        depth: Int,
        result: LinkedHashMap<String, TrackItem>,
    ) {
        if (depth > 16) return
        val childrenUri = DocumentsContract.buildChildDocumentsUriUsingTree(treeUri, documentId)
        val projection = arrayOf(
            DocumentsContract.Document.COLUMN_DOCUMENT_ID,
            DocumentsContract.Document.COLUMN_DISPLAY_NAME,
            DocumentsContract.Document.COLUMN_MIME_TYPE,
            DocumentsContract.Document.COLUMN_SIZE,
            DocumentsContract.Document.COLUMN_LAST_MODIFIED,
        )
        try {
            context.contentResolver.query(childrenUri, projection, null, null, null)?.use { cursor ->
                val idCol = cursor.getColumnIndex(DocumentsContract.Document.COLUMN_DOCUMENT_ID)
                val nameCol = cursor.getColumnIndex(DocumentsContract.Document.COLUMN_DISPLAY_NAME)
                val mimeCol = cursor.getColumnIndex(DocumentsContract.Document.COLUMN_MIME_TYPE)
                val sizeCol = cursor.getColumnIndex(DocumentsContract.Document.COLUMN_SIZE)
                val dateCol = cursor.getColumnIndex(DocumentsContract.Document.COLUMN_LAST_MODIFIED)
                while (cursor.moveToNext()) {
                    val childId = if (idCol >= 0) cursor.getString(idCol) else continue
                    val name = if (nameCol >= 0) cursor.getString(nameCol) else "Unknown track"
                    val mime = if (mimeCol >= 0) cursor.getString(mimeCol) else ""
                    val size = if (sizeCol >= 0) cursor.getLong(sizeCol) else 0L
                    val date = if (dateCol >= 0) cursor.getLong(dateCol) else 0L
                    if (mime == DocumentsContract.Document.MIME_TYPE_DIR) {
                        scanTree(context, treeUri, childId, depth + 1, result)
                    } else if (isAudio(name) || mime.startsWith("audio/")) {
                        val childUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, childId)
                        result.putIfAbsent(
                            childUri.toString(),
                            TrackItem(childUri.toString(), name, "Unknown artist", "Unknown album", 0L, size, date),
                        )
                    }
                }
            }
        } catch (e: Exception) {
            android.util.Log.w("REXA", "scanTree failed $childrenUri", e)
            val fallback = DocumentFile.fromTreeUri(context, treeUri)
            if (fallback != null) scanDocumentFile(context, fallback, depth, result)
        }
    }

    private fun scanDocumentFile(
        context: Context,
        document: DocumentFile,
        depth: Int,
        result: LinkedHashMap<String, TrackItem>,
    ) {
        if (depth > 16) return
        if (document.isDirectory) {
            val children = runCatching { document.listFiles() }.getOrDefault(emptyArray())
            children.forEach { scanDocumentFile(context, it, depth + 1, result) }
            return
        }
        if (document.isFile && isAudio(document.name)) {
            result.putIfAbsent(
                document.uri.toString(),
                TrackItem(
                    document.uri.toString(),
                    document.name ?: "Unknown track",
                    "Unknown artist",
                    "Unknown album",
                    0L,
                    document.length(),
                    document.lastModified(),
                ),
            )
        }
    }

    private fun isAudio(name: String?): Boolean {
        if (name == null) return false
        return name.substringAfterLast('.', "").lowercase() in audioExtensions
    }

    suspend fun enrichMetadata(context: Context, tracks: List<TrackItem>): List<TrackItem> = withContext(Dispatchers.IO) {
        tracks.map { track ->
            if (track.durationMs > 0L && track.artist != "Unknown artist" && track.album != "Unknown album") return@map track
            val retriever = MediaMetadataRetriever()
            try {
                synchronized(contentProviderLock) {
                    retriever.setDataSource(context, track.uri)
                    val title = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_TITLE)
                        ?.takeIf { it.isNotBlank() } ?: track.name
                    val artist = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_ARTIST)
                        ?.takeIf { it.isNotBlank() } ?: track.artist
                    val album = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_ALBUM)
                        ?.takeIf { it.isNotBlank() } ?: track.album
                    val duration = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)
                        ?.toLongOrNull() ?: track.durationMs
                    val cdTrack = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_CD_TRACK_NUMBER)
                    val trackNo = cdTrack?.substringBefore('/')?.trim()?.toIntOrNull() ?: track.trackNumber
                    val discRaw = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DISC_NUMBER)
                    val discNo = discRaw?.substringBefore('/')?.trim()?.toIntOrNull() ?: track.discNumber
                    track.copy(name = title, artist = artist, album = album, durationMs = duration, trackNumber = trackNo, discNumber = discNo)
                }
            } catch (_: Exception) {
                track
            } finally {
                runCatching { retriever.release() }
            }
        }
    }

    private fun readTrack(context: Context, uri: Uri, fallbackName: String, dateAdded: Long): TrackItem {
        var title = fallbackName.ifBlank { "Unknown track" }
        var artist = "Unknown artist"
        var album = "Unknown album"
        var durationMs = 0L
        var sizeBytes = 0L
        var trackNumber = 0
        var discNumber = 0
        val retriever = MediaMetadataRetriever()
        try {
            synchronized(contentProviderLock) {
                retriever.setDataSource(context, uri)
                title = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_TITLE)
                    ?.takeIf { it.isNotBlank() } ?: title
                artist = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_ARTIST)
                    ?.takeIf { it.isNotBlank() } ?: "Unknown artist"
                album = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_ALBUM)
                    ?.takeIf { it.isNotBlank() } ?: "Unknown album"
                durationMs = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)
                    ?.toLongOrNull() ?: 0L
                val cdTrack = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_CD_TRACK_NUMBER)
                trackNumber = cdTrack?.substringBefore('/')?.trim()?.toIntOrNull() ?: 0
                val discRaw = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DISC_NUMBER)
                discNumber = discRaw?.substringBefore('/')?.trim()?.toIntOrNull() ?: 0
            }
        } catch (_: Exception) {
        } finally {
            runCatching { retriever.release() }
        }

        try {
            synchronized(contentProviderLock) {
                context.contentResolver.query(uri, null, null, null, null)?.use { cursor ->
                    val sizeIndex = cursor.getColumnIndex(OpenableColumns.SIZE)
                    if (cursor.moveToFirst()) {
                        if (sizeIndex >= 0) sizeBytes = cursor.getLong(sizeIndex)
                    }
                }
            }
        } catch (_: Exception) {
        }

        return TrackItem(uri.toString(), title, artist, album, durationMs, sizeBytes, dateAdded, trackNumber, discNumber)
    }
}
