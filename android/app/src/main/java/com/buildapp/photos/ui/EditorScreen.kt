package com.buildapp.photos.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.AutoFixHigh
import androidx.compose.material.icons.filled.Check
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedButton
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.ColorMatrix
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import coil.compose.AsyncImage
import coil.request.ImageRequest
import com.buildapp.photos.api.MediaItem
import com.buildapp.photos.api.PhotoApi
import com.buildapp.photos.api.Urls
import androidx.compose.runtime.rememberCoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonPrimitive

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun EditorScreen(
    item: MediaItem,
    serverUrl: String,
    onBack: () -> Unit,
    /** The photo changed on the server and the editor stays open. */
    onChanged: () -> Unit,
    onSaved: () -> Unit,
) {
    val api = remember(serverUrl) { PhotoApi.create(serverUrl) }
    var brightness by remember { mutableStateOf(1.0f) }
    var contrast by remember { mutableStateOf(1.0f) }
    var saturation by remember { mutableStateOf(1.0f) }
    var sharpness by remember { mutableStateOf(1.0f) }
    var warmth by remember { mutableStateOf(0.0f) }
    var saving by remember { mutableStateOf(false) }
    // On the preview URL: new for every open and every server-side change, or
    // the image cache would show an earlier state of the photo.
    var version by remember { mutableStateOf(java.util.UUID.randomUUID().toString()) }
    val scope = rememberCoroutineScope()
    val context = LocalContext.current

    fun saveEdit(saveCopy: Boolean) {
        scope.launch {
            saving = true
            val params: Map<String, JsonElement> = mapOf(
                "brightness" to JsonPrimitive(brightness.toDouble()),
                "contrast" to JsonPrimitive(contrast.toDouble()),
                "saturation" to JsonPrimitive(saturation.toDouble()),
                "sharpness" to JsonPrimitive(sharpness.toDouble()),
                "warmth" to JsonPrimitive(warmth.toDouble()),
                "save_copy" to JsonPrimitive(saveCopy),
            )
            val ok = try {
                withContext(Dispatchers.IO) { api.edit(item.id, params) }
                true
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                android.widget.Toast.makeText(
                    context, "Save failed: ${e.message}",
                    android.widget.Toast.LENGTH_SHORT,
                ).show()
                false
            }
            saving = false
            if (ok) {
                if (saveCopy) {
                    android.widget.Toast.makeText(context, "Saved edited copy", android.widget.Toast.LENGTH_SHORT).show()
                }
                onSaved()
            }
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Edit · ${item.name}", maxLines = 1) },
                navigationIcon = {
                    IconButton(onClick = onBack) { Icon(Icons.Default.ArrowBack, null) }
                },
                actions = {
                    IconButton(
                        enabled = !saving,
                        onClick = {
                            scope.launch {
                                saving = true
                                val params: Map<String, JsonElement> = mapOf(
                                    "auto_enhance" to JsonPrimitive(true),
                                )
                                val ok = try {
                                    withContext(Dispatchers.IO) { api.edit(item.id, params) }
                                    true
                                } catch (e: kotlinx.coroutines.CancellationException) {
                                    throw e
                                } catch (e: Exception) {
                                    android.widget.Toast.makeText(
                                        context, "Auto-enhance failed: ${e.message}",
                                        android.widget.Toast.LENGTH_SHORT,
                                    ).show()
                                    false
                                }
                                saving = false
                                if (ok) {
                                    version = java.util.UUID.randomUUID().toString()
                                    onChanged()
                                }
                            }
                        },
                    ) {
                        Icon(Icons.Default.AutoFixHigh, contentDescription = "Auto-enhance")
                    }
                    IconButton(
                        enabled = !saving,
                        onClick = { saveEdit(saveCopy = false) },
                    ) { Icon(Icons.Default.Check, contentDescription = "Apply") }
                },
            )
        },
    ) { padding ->
        Column(Modifier.padding(padding).fillMaxSize()) {
            Box(
                Modifier
                    .weight(1f)
                    .fillMaxWidth(),
                contentAlignment = Alignment.Center,
            ) {
                // Built by Urls so the version joins with the right separator:
                // "+ &v=" on a URL without "?" made /full&v=0, a 404.
                val url = Urls.full(
                    serverUrl, item.id,
                    asJpeg = item.ext.equals(".heic", true) || item.ext.equals(".heif", true),
                    version = version,
                )
                val liveFilter = remember(brightness, contrast, saturation, warmth) {
                    val satM = ColorMatrix().apply { setToSaturation(saturation) }
                    val t = 128f * (1f - contrast)
                    val rShift = warmth * 28f
                    val bShift = -warmth * 28f
                    val bcM = ColorMatrix(
                        floatArrayOf(
                            brightness * contrast, 0f, 0f, 0f, t + rShift,
                            0f, brightness * contrast, 0f, 0f, t,
                            0f, 0f, brightness * contrast, 0f, t + bShift,
                            0f, 0f, 0f, 1f, 0f,
                        ),
                    )
                    bcM.timesAssign(satM)
                    ColorFilter.colorMatrix(bcM)
                }
                AsyncImage(
                    model = ImageRequest.Builder(context).data(url).crossfade(true).build(),
                    contentDescription = item.name,
                    contentScale = ContentScale.Fit,
                    colorFilter = liveFilter,
                    modifier = Modifier.fillMaxSize(),
                )
            }
            Column(
                Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                EditSlider("Brightness", brightness) { brightness = it }
                EditSlider("Contrast", contrast) { contrast = it }
                EditSlider("Saturation", saturation) { saturation = it }
                EditSlider("Sharpness", sharpness) { sharpness = it }
                EditSlider("Warmth", warmth, range = -1f..1f) { warmth = it }
                Row(
                    Modifier.fillMaxWidth().padding(top = 6.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    OutlinedButton(
                        enabled = !saving,
                        onClick = { saveEdit(saveCopy = true) },
                        modifier = Modifier.weight(1f),
                    ) { Text("Save Copy") }
                    OutlinedButton(
                        enabled = !saving,
                        onClick = {
                            scope.launch {
                                saving = true
                                val ok = try {
                                    withContext(Dispatchers.IO) { api.revert(item.id) }
                                    true
                                } catch (e: kotlinx.coroutines.CancellationException) {
                                    throw e
                                } catch (e: Exception) {
                                    android.widget.Toast.makeText(
                                        context, "No original backup to revert",
                                        android.widget.Toast.LENGTH_SHORT,
                                    ).show()
                                    false
                                }
                                saving = false
                                if (ok) {
                                    brightness = 1f; contrast = 1f; saturation = 1f; sharpness = 1f; warmth = 0f
                                    version = java.util.UUID.randomUUID().toString()
                                    onChanged()
                                    android.widget.Toast.makeText(context, "Reverted to original", android.widget.Toast.LENGTH_SHORT).show()
                                }
                            }
                        },
                        modifier = Modifier.weight(1f),
                    ) { Text("Revert") }
                }
            }
        }
    }
}

@Composable
private fun EditSlider(
    label: String,
    value: Float,
    range: ClosedFloatingPointRange<Float> = 0f..2f,
    onChange: (Float) -> Unit,
) {
    Column(Modifier.fillMaxWidth()) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(label, modifier = Modifier.weight(1f))
            Text("%.2f".format(value), color = Color.Gray)
        }
        Slider(
            value = value, onValueChange = onChange,
            valueRange = range, steps = 39,
        )
    }
}
