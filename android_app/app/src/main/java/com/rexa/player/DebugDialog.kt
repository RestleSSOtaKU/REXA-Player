package com.rexa.player

import android.content.Intent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.FileProvider
import java.io.File

@Composable
fun DebugDialog(
    accent: androidx.compose.ui.graphics.Color,
    onDismiss: () -> Unit,
    onMark: (String) -> Unit,
    onExport: () -> String,
    enabled: Boolean,
    onEnabled: (Boolean) -> Unit,
    logFile: String?,
) {
    val context = LocalContext.current
    var preview by remember { mutableStateOf("") }
    var note by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = RexaColors.SurfaceRaised,
        titleContentColor = RexaColors.TextPrimary,
        textContentColor = RexaColors.TextSecondary,
        title = { Text("Debug log") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Tap Mark when a glitch happens. Tell me the label/time and share the log.", fontSize = 12.sp)
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text("Logging enabled", color = RexaColors.TextPrimary, fontSize = 13.sp)
                    Switch(checked = enabled, onCheckedChange = onEnabled)
                }
                if (logFile != null) Text("File: $logFile", fontSize = 10.sp, color = RexaColors.TextSecondary)
                OutlinedTextField(
                    value = note,
                    onValueChange = { note = it },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                    label = { Text("Mark note, e.g. stutter 01:23") },
                )
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { onMark(note.ifBlank { "manual mark" }); note = ""; preview = "Marked" }) { Text("Mark", fontSize = 12.sp) }
                    OutlinedButton(onClick = { preview = onExport().takeLast(4000) }) { Text("Preview", fontSize = 12.sp) }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = {
                        val text = onExport()
                        val send = Intent(Intent.ACTION_SEND).apply {
                            type = "text/plain"
                            putExtra(Intent.EXTRA_SUBJECT, "REXA debug log")
                            putExtra(Intent.EXTRA_TEXT, text.take(100_000))
                        }
                        context.startActivity(Intent.createChooser(send, "Share REXA debug log"))
                    }) { Text("Share", fontSize = 12.sp) }
                    OutlinedButton(onClick = {
                        val f = DebugLog.file()
                        if (f != null && f.exists()) {
                            try {
                                val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", f)
                                val send = Intent(Intent.ACTION_SEND).apply {
                                    type = "text/plain"
                                    putExtra(Intent.EXTRA_STREAM, uri)
                                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                                }
                                context.startActivity(Intent.createChooser(send, "Share log file"))
                            } catch (_: Exception) {
                                preview = "FileProvider not configured; use Share text."
                            }
                        }
                    }) { Text("Share file", fontSize = 12.sp) }
                }
                if (preview.isNotBlank()) {
                    Text(
                        preview,
                        fontSize = 10.sp,
                        color = RexaColors.TextSecondary,
                        modifier = Modifier.fillMaxWidth().heightIn(max = 180.dp).verticalScroll(rememberScrollState()),
                    )
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Close", color = accent) } },
    )
}
