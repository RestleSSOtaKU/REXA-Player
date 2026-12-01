@file:OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)

package com.rexa.player

import android.content.Intent
import android.graphics.Bitmap
import android.widget.Toast
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBars
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChange
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private sealed class LibraryRowModel {
    data class Header(val key: String, val title: String, val subtitle: String = "", val sampleUri: String = "", val count: Int = 0) : LibraryRowModel()
    data class Track(val track: TrackItem) : LibraryRowModel()
}

@Composable
fun LibraryScreen(
    modifier: Modifier = Modifier,
    tracks: List<TrackItem>,
    visibleTracks: List<TrackItem>,
    activeUri: String?,
    search: String,
    onSearch: (String) -> Unit,
    sort: SortMode,
    onSort: (SortMode) -> Unit,
    isScanning: Boolean,
    accent: Color = RexaColors.Crimson,
    density: LibraryDensity = LibraryDensity.COMFORTABLE,
    onDensity: (LibraryDensity) -> Unit = {},
    onFolder: () -> Unit,
    onFiles: () -> Unit,
    onRescan: () -> Unit,
    onRemove: (List<TrackItem>) -> Unit,
    onPlay: (TrackItem) -> Unit,
    onClose: (() -> Unit)? = null,
) {
    val context = LocalContext.current
    val rows = remember(visibleTracks, sort) { buildLibraryRows(visibleTracks, sort) }
    val listState = rememberLazyListState()
    val scope = rememberCoroutineScope()
    var selectionMode by remember { mutableStateOf(false) }
    var selectedUris by remember { mutableStateOf(setOf<String>()) }
    var detailsTrack by remember { mutableStateOf<TrackItem?>(null) }

    fun exitSelection() {
        selectionMode = false
        selectedUris = emptySet()
    }

    val indexEntries = remember(rows, sort) {
        buildList {
            rows.forEachIndexed { idx, row ->
                when (row) {
                    is LibraryRowModel.Header -> {
                        val label = when (sort) {
                            SortMode.ARTIST_ALBUM -> row.title.trim().firstOrNull()?.uppercaseChar()?.let {
                                if (it.isLetterOrDigit()) it.toString() else "#"
                            } ?: "#"
                            else -> null
                        }
                        if (label != null) add(label to idx)
                    }
                    is LibraryRowModel.Track -> if (sort == SortMode.NAME) {
                        val c = row.track.name.trim().firstOrNull()?.uppercaseChar() ?: '#'
                        val key = if (c.isLetterOrDigit()) c.toString() else "#"
                        if (none { it.first == key }) add(key to idx)
                    }
                }
            }
        }.distinctBy { it.first }
    }

    val albumTrackCounts = remember(rows) {
        val counts = mutableMapOf<String, Int>()
        var currentCount = 0
        var currentTracks = mutableListOf<String>()
        fun flush() {
            if (currentTracks.isNotEmpty()) {
                currentTracks.forEach { counts[it] = currentCount }
                currentTracks = mutableListOf()
            }
        }
        rows.forEach { row ->
            when (row) {
                is LibraryRowModel.Header -> {
                    flush()
                    currentCount = row.count
                }
                is LibraryRowModel.Track -> currentTracks += row.track.uriString
            }
        }
        flush()
        counts
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .background(androidx.compose.ui.graphics.lerp(RexaColors.Midnight, accent, 0.07f))
            .windowInsetsPadding(WindowInsets.statusBars)
            .padding(horizontal = 16.dp, vertical = 14.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Row(modifier = Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(
                    text = if (selectionMode) "${selectedUris.size} selected" else "REXA Library",
                    color = RexaColors.TextPrimary,
                    fontSize = 20.sp,
                    fontWeight = FontWeight.Bold,
                )
                Text(
                    text = if (isScanning) "Scanning…" else "${tracks.size} tracks",
                    color = if (isScanning) accent else RexaColors.TextSecondary,
                    fontSize = 11.sp,
                )
            }
            if (selectionMode) {
                TextButton(onClick = { exitSelection() }) { Text("Cancel") }
                TextButton(
                    onClick = {
                        val toRemove = tracks.filter { it.uriString in selectedUris }
                        if (toRemove.isNotEmpty()) onRemove(toRemove)
                        exitSelection()
                    },
                    enabled = selectedUris.isNotEmpty(),
                ) { Text("Remove") }
            } else {
                IconButton(onClick = onRescan, enabled = !isScanning) {
                    Icon(RexaIcons.Rescan, contentDescription = "Rescan", tint = RexaColors.TextSecondary)
                }
                if (onClose != null) {
                    IconButton(onClick = onClose) {
                        Icon(RexaIcons.Close, contentDescription = "Close", tint = RexaColors.TextSecondary)
                    }
                }
            }
        }

        if (!selectionMode) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = onFiles, enabled = !isScanning, modifier = Modifier.weight(1f)) {
                    Icon(RexaIcons.Music, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("Files", fontSize = 12.sp)
                }
                Button(
                    onClick = onFolder,
                    enabled = !isScanning,
                    modifier = Modifier.weight(1f),
                    colors = androidx.compose.material3.ButtonDefaults.buttonColors(containerColor = accent, contentColor = androidx.compose.ui.graphics.Color.White),
                ) {
                    Icon(RexaIcons.Folder, contentDescription = null, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("Folder", fontSize = 12.sp)
                }
            }

            var searchExpanded by remember { mutableStateOf(search.isNotBlank()) }
            var sortMenu by remember { mutableStateOf(false) }
            var densityMenu by remember { mutableStateOf(false) }

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box {
                    OutlinedButton(
                        onClick = { sortMenu = true },
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
                        modifier = Modifier.height(36.dp),
                    ) {
                        Text(sort.label, fontSize = 11.sp, maxLines = 1)
                    }
                    DropdownMenu(expanded = sortMenu, onDismissRequest = { sortMenu = false }) {
                        SortMode.entries.forEach { mode ->
                            DropdownMenuItem(
                                text = { Text(mode.label, color = if (sort == mode) accent else RexaColors.TextPrimary) },
                                onClick = { onSort(mode); sortMenu = false },
                            )
                        }
                    }
                }

                Box {
                    OutlinedButton(
                        onClick = { densityMenu = true },
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
                        modifier = Modifier.height(36.dp),
                    ) {
                        Text(density.label, fontSize = 11.sp, maxLines = 1)
                    }
                    DropdownMenu(expanded = densityMenu, onDismissRequest = { densityMenu = false }) {
                        LibraryDensity.entries.forEach { d ->
                            DropdownMenuItem(
                                text = { Text(d.label, color = if (density == d) accent else RexaColors.TextPrimary) },
                                onClick = { onDensity(d); densityMenu = false },
                            )
                        }
                    }
                }

                if (searchExpanded || search.isNotBlank()) {
                    OutlinedTextField(
                        value = search,
                        onValueChange = onSearch,
                        singleLine = true,
                        leadingIcon = { Icon(RexaIcons.Search, contentDescription = null, tint = RexaColors.TextSecondary) },
                        trailingIcon = {
                            IconButton(onClick = {
                                if (search.isNotBlank()) onSearch("") else searchExpanded = false
                            }) {
                                Icon(RexaIcons.Close, contentDescription = "Close search", tint = RexaColors.TextSecondary)
                            }
                        },
                        placeholder = { Text("Search", fontSize = 12.sp) },
                        modifier = Modifier.weight(1f).height(52.dp),
                        shape = RoundedCornerShape(14.dp),
                    )
                } else {
                    Spacer(Modifier.weight(1f))
                    IconButton(onClick = { searchExpanded = true }) {
                        Icon(RexaIcons.Search, contentDescription = "Search", tint = RexaColors.TextSecondary)
                    }
                }
            }
        }

        if (visibleTracks.isEmpty()) {
            Card(
                modifier = Modifier.fillMaxWidth(),
                colors = CardDefaults.cardColors(containerColor = RexaColors.SurfaceRaised),
                shape = RoundedCornerShape(14.dp),
            ) {
                Column(Modifier.padding(16.dp)) {
                    Text("No tracks yet", color = RexaColors.TextPrimary, fontSize = 13.sp)
                    Spacer(Modifier.height(4.dp))
                    Text(
                        "Add a folder or pick files. Folder access is remembered on next launch.",
                        color = RexaColors.TextSecondary,
                        fontSize = 11.sp,
                    )
                }
            }
            return
        }

        Box(Modifier.fillMaxWidth().weight(1f)) {
            LazyColumn(
                state = listState,
                contentPadding = PaddingValues(bottom = 18.dp, end = if (indexEntries.isNotEmpty() && !selectionMode) 18.dp else 0.dp),
                verticalArrangement = Arrangement.spacedBy(density.rowGap.dp),
                modifier = Modifier.fillMaxSize(),
            ) {
                itemsIndexed(rows, key = { _, row ->
                    when (row) {
                        is LibraryRowModel.Header -> "h:${row.key}"
                        is LibraryRowModel.Track -> "t:${row.track.uriString}"
                    }
                }) { _, row ->
                    when (row) {
                        is LibraryRowModel.Header -> GroupHeader(row, accent = accent, density = density)
                        is LibraryRowModel.Track -> LibraryRow(
                            track = row.track,
                            active = row.track.uriString == activeUri,
                            selectionMode = selectionMode,
                            selected = row.track.uriString in selectedUris,
                            showArtist = sort != SortMode.ARTIST_ALBUM,
                            albumTrackCount = albumTrackCounts[row.track.uriString] ?: 0,
                            accent = accent,
                            density = density,
                            onPlay = {
                                if (selectionMode) {
                                    selectedUris = selectedUris.toMutableSet().apply {
                                        if (!add(row.track.uriString)) remove(row.track.uriString)
                                    }
                                } else onPlay(row.track)
                            },
                            onLongPress = {
                                if (!selectionMode) {
                                    selectionMode = true
                                    selectedUris = setOf(row.track.uriString)
                                }
                            },
                            onSelectToggle = { checked ->
                                selectedUris = selectedUris.toMutableSet().apply {
                                    if (checked) add(row.track.uriString) else remove(row.track.uriString)
                                }
                            },
                            onRemove = { onRemove(listOf(row.track)) },
                            onSelect = {
                                selectionMode = true
                                selectedUris = selectedUris + row.track.uriString
                            },
                            onShowInExplorer = {
                                val uri = row.track.uri
                                val intent = Intent(Intent.ACTION_VIEW).apply {
                                    setDataAndType(uri, "audio/*")
                                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                                }
                                runCatching { context.startActivity(Intent.createChooser(intent, "Open with")) }
                                    .onFailure { Toast.makeText(context, "No app can open this file", Toast.LENGTH_SHORT).show() }
                            },
                            onDetails = { detailsTrack = row.track },
                        )
                    }
                }
            }

            if (indexEntries.isNotEmpty() && !selectionMode) {
                AlphabetScrubber(
                    entries = indexEntries,
                    accent = accent,
                    modifier = Modifier
                        .align(Alignment.CenterEnd)
                        .fillMaxHeight()
                        .width(18.dp)
                        .padding(end = 0.dp),
                    onSelect = { targetIndex -> scope.launch { listState.scrollToItem(targetIndex) } },
                )
            }
        }
    }

    detailsTrack?.let { track ->
        AlertDialog(
            onDismissRequest = { detailsTrack = null },
            title = { Text("Track properties") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(track.name, fontWeight = FontWeight.SemiBold)
                    Text("Artist: ${track.artist}", fontSize = 12.sp, color = RexaColors.TextSecondary)
                    Text("Album: ${track.album}", fontSize = 12.sp, color = RexaColors.TextSecondary)
                    Text("Duration: ${fmtTimeMs(track.durationMs)}", fontSize = 12.sp, color = RexaColors.TextSecondary)
                    Text("URI: ${track.uriString}", fontSize = 11.sp, color = RexaColors.TextSecondary, maxLines = 3, overflow = TextOverflow.Ellipsis)
                }
            },
            confirmButton = { TextButton(onClick = { detailsTrack = null }) { Text("Close") } },
        )
    }
}

private fun buildLibraryRows(tracks: List<TrackItem>, sort: SortMode): List<LibraryRowModel> {
    if (tracks.isEmpty()) return emptyList()
    return when (sort) {
        SortMode.ARTIST_ALBUM -> {
            val rows = mutableListOf<LibraryRowModel>()
            var i = 0
            var groupIdx = 0
            while (i < tracks.size) {
                val track = tracks[i]
                val artist = track.artist.ifBlank { "Unknown artist" }
                val album = track.album.ifBlank { "Unknown album" }
                var j = i
                while (j < tracks.size) {
                    val t = tracks[j]
                    val a = t.artist.ifBlank { "Unknown artist" }
                    val al = t.album.ifBlank { "Unknown album" }
                    if (a != artist || al != album) break
                    j++
                }
                rows += LibraryRowModel.Header(
                    key = "${groupIdx}_${artist}|${album}",
                    title = artist,
                    subtitle = album,
                    sampleUri = track.uriString,
                    count = j - i,
                )
                for (k in i until j) rows += LibraryRowModel.Track(tracks[k])
                i = j
                groupIdx++
            }
            rows
        }
        SortMode.NAME -> {
            val rows = mutableListOf<LibraryRowModel>()
            var lastKey: String? = null
            tracks.forEach { track ->
                val c = track.name.trim().firstOrNull()?.uppercaseChar() ?: '#'
                val key = if (c.isLetterOrDigit()) c.toString() else "#"
                if (key != lastKey) {
                    rows += LibraryRowModel.Header(key = "letter:$key", title = key)
                    lastKey = key
                }
                rows += LibraryRowModel.Track(track)
            }
            rows
        }
        else -> tracks.map { LibraryRowModel.Track(it) }
    }
}

@Composable
private fun GroupHeader(header: LibraryRowModel.Header, accent: Color = RexaColors.Crimson, density: LibraryDensity = LibraryDensity.COMFORTABLE) {
    val context = LocalContext.current
    val coverBitmap by produceState<Bitmap?>(initialValue = null, key1 = header.sampleUri) {
        value = withContext(Dispatchers.IO) {
            if (header.sampleUri.isBlank()) null
            else loadCover(context, android.net.Uri.parse(header.sampleUri), 112)
        }
    }
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(top = 8.dp, bottom = 2.dp, start = 2.dp, end = 2.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            Modifier
                .size(density.coverSize.dp)
                .clip(RoundedCornerShape(10.dp))
                .background(RexaColors.SurfaceRaised),
            contentAlignment = Alignment.Center,
        ) {
            if (coverBitmap != null) {
                Image(
                    bitmap = coverBitmap!!.asImageBitmap(),
                    contentDescription = null,
                    modifier = Modifier.fillMaxSize(),
                )
            } else {
                Icon(RexaIcons.Music, contentDescription = null, tint = accent, modifier = Modifier.size(20.dp))
            }
        }
        Spacer(Modifier.width(10.dp))
        Column(Modifier.weight(1f)) {
            Text(
                text = header.title,
                color = accent,
                fontSize = density.headerFontSp.sp,
                fontWeight = FontWeight.Bold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (header.subtitle.isNotBlank()) {
                Text(
                    text = header.subtitle,
                    color = RexaColors.TextSecondary,
                    fontSize = density.headerSubSp.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
        if (header.count > 0) {
            Text(
                text = "${header.count} tr.",
                color = RexaColors.TextSecondary,
                fontSize = density.headerSubSp.sp,
                fontWeight = FontWeight.Medium,
            )
        }
    }
}

@Composable
private fun AlphabetScrubber(
    entries: List<Pair<String, Int>>,
    accent: Color = RexaColors.Crimson,
    modifier: Modifier = Modifier,
    onSelect: (Int) -> Unit,
) {
    var heightPx by remember { mutableIntStateOf(1) }
    var lastIndex by remember { mutableIntStateOf(-1) }

    fun pick(yPx: Float) {
        if (entries.isEmpty()) return
        val h = heightPx.coerceAtLeast(1)
        val clamped = yPx.coerceIn(0f, (h - 1).toFloat())
        val idx = ((clamped / h) * entries.size).toInt().coerceIn(0, entries.lastIndex)
        if (idx != lastIndex) {
            lastIndex = idx
            onSelect(entries[idx].second)
        }
    }

    LaunchedEffect(entries) { lastIndex = -1 }

    Column(
        modifier = modifier
            .onSizeChanged { heightPx = it.height }
            .padding(end = 0.dp)
            .pointerInput(entries) {
                awaitEachGesture {
                    val down = awaitFirstDown(requireUnconsumed = false)
                    pick(down.position.y)
                    do {
                        val event = awaitPointerEvent()
                        event.changes.forEach { change ->
                            if (change.positionChange().y != 0f || change.positionChange().x != 0f) {
                                pick(change.position.y)
                            }
                            change.consume()
                        }
                    } while (event.changes.any { it.pressed })
                    lastIndex = -1
                }
            }
            .padding(vertical = 4.dp),
        verticalArrangement = Arrangement.SpaceBetween,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        entries.forEach { (label, _) ->
            Text(
                text = label,
                color = accent.copy(alpha = 0.88f),
                fontSize = 9.sp,
                fontWeight = FontWeight.SemiBold,
                modifier = Modifier.padding(vertical = 1.dp),
            )
        }
    }
}

@Composable
private fun LibraryRow(
    track: TrackItem,
    active: Boolean,
    selectionMode: Boolean,
    selected: Boolean,
    showArtist: Boolean,
    albumTrackCount: Int = 0,
    accent: Color = RexaColors.Crimson,
    density: LibraryDensity = LibraryDensity.COMFORTABLE,
    onPlay: () -> Unit,
    onLongPress: () -> Unit,
    onSelectToggle: (Boolean) -> Unit,
    onRemove: () -> Unit,
    onSelect: () -> Unit,
    onShowInExplorer: () -> Unit,
    onDetails: () -> Unit,
) {
    var menuOpen by remember { mutableStateOf(false) }
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .combinedClickable(onClick = onPlay, onLongClick = { if (!selectionMode) menuOpen = true else onLongPress() }),
        colors = CardDefaults.cardColors(
            containerColor = if (active || selected) accent.copy(alpha = 0.18f) else RexaColors.SurfaceRaised.copy(alpha = 0.72f),
        ),
        shape = RoundedCornerShape(12.dp),
    ) {
        Row(Modifier.fillMaxWidth().padding(horizontal = density.rowPadH.dp, vertical = density.rowPadV.dp), verticalAlignment = Alignment.CenterVertically) {
            if (selectionMode) {
                Checkbox(
                    checked = selected,
                    onCheckedChange = onSelectToggle,
                    colors = androidx.compose.material3.CheckboxDefaults.colors(checkedColor = accent, checkmarkColor = Color.White),
                )
                Spacer(Modifier.width(4.dp))
            }
            Column(Modifier.weight(1f)) {
                val titlePrefix = if (!showArtist && albumTrackCount > 1 && track.trackNumber > 0) "${track.trackNumber}. " else ""
                Text(
                    text = titlePrefix + track.name,
                    color = RexaColors.TextPrimary,
                    fontSize = density.rowFontSp.sp,
                    fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                if (showArtist && track.artist.isNotBlank()) {
                    Spacer(Modifier.height(2.dp))
                    Text(
                        text = track.artist,
                        color = RexaColors.TextSecondary,
                        fontSize = density.subFontSp.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            if (!selectionMode) {
                Text(
                    text = fmtTimeMs(track.durationMs),
                    color = RexaColors.TextSecondary,
                    fontSize = density.subFontSp.sp,
                )
            }
            DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                DropdownMenuItem(text = { Text("Show in explorer") }, onClick = { menuOpen = false; onShowInExplorer() })
                DropdownMenuItem(text = { Text("Delete from playlist") }, onClick = { menuOpen = false; onRemove() })
                DropdownMenuItem(text = { Text("Select") }, onClick = { menuOpen = false; onSelect() })
                DropdownMenuItem(text = { Text("Properties") }, onClick = { menuOpen = false; onDetails() })
            }
        }
    }
}
