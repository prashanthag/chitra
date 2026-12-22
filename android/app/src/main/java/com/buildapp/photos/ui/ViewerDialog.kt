package com.buildapp.photos.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.ui.graphics.Brush
import android.content.Intent
import android.view.ViewGroup
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AddToPhotos
import androidx.compose.material.icons.filled.DriveFileMove
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.LockOpen
import androidx.compose.material.icons.filled.Archive
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.FavoriteBorder
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.Restore
import androidx.compose.material.icons.filled.RotateRight
import androidx.compose.material.icons.filled.Share
import androidx.compose.material.icons.filled.Unarchive
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import com.buildapp.photos.api.PhotoApi
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.MediaItem as ExoMediaItem
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.ui.PlayerView
import coil.compose.AsyncImage
import com.buildapp.photos.api.Auth
import com.buildapp.photos.api.MediaItem
import com.buildapp.photos.api.Urls

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun ViewerDialog(
    items: List<MediaItem>,
    initialIndex: Int,
    serverUrl: String,
    onDismiss: () -> Unit,
    onToggleFavorite: (MediaItem) -> Unit,
    onTrash: (MediaItem) -> Unit = {},
    onArchive: (MediaItem) -> Unit = {},
    onRestore: (MediaItem) -> Unit = {},
    onRotate: (MediaItem) -> Unit = {},
    onEdit: (MediaItem) -> Unit = {},
    onAddToAlbum: ((MediaItem) -> Unit)? = null,
    /** Lock (or, in the Locked folder, unlock) the item; null hides the button. */
    onLock: ((MediaItem) -> Unit)? = null,
    lockedView: Boolean = false,
    /** Move the item into another folder album (files move on disk). */
    onMove: ((MediaItem) -> Unit)? = null,
    /** Members never delete or rewrite files: edit, rotate and trash are not offered. */
    canDelete: Boolean = true,
) {
    if (items.isEmpty()) {
        LaunchedEffect(Unit) { onDismiss() }
        return
    }
    // A full-screen layer in the app's own window, not a dialog window: a
    // dialog kept the size it opened with, so after a rotation or an unfold
    // the photo sat off-centre with the app showing beside it. Here it always
    // has the app's size; Back closes it, and it takes every touch meant for
    // the screen underneath.
    BackHandler(onBack = onDismiss)
    Box(
        Modifier
            .fillMaxSize()
            .background(Color.Black)
            .pointerInput(Unit) { detectTapGestures { } },
    ) {
        val pagerState = rememberPagerState(
            initialPage = initialIndex.coerceIn(0, items.size - 1),
        ) { items.size }
        val item = items[pagerState.currentPage.coerceIn(0, items.size - 1)]

        Box(Modifier.fillMaxSize()) {
            HorizontalPager(state = pagerState, modifier = Modifier.fillMaxSize()) { page ->
                val m = items.getOrNull(page) ?: return@HorizontalPager
                if (m.kind == "video") {
                    // Only the settled page gets a live player, so swiping
                    // never spins up multiple decoders.
                    if (pagerState.settledPage == page) {
                        VideoPlayer(url = Urls.play(serverUrl, m.id))
                    } else {
                        Box(Modifier.fillMaxSize().background(Color.Black)) {
                            AsyncImage(
                                model = Urls.thumb(serverUrl, m.id, m.editVersion, w = 1024),
                                contentDescription = m.name,
                                contentScale = ContentScale.Fit,
                                modifier = Modifier.fillMaxSize(),
                            )
                        }
                    }
                } else {
                    // The cached 2048px preview: EXIF-rotated, HEIC/TIFF
                    // flattened, immutable-cached. The original (full?as=jpeg)
                    // was re-encoded by the server on every swipe.
                    AsyncImage(
                        model = Urls.preview(serverUrl, m.id, m.editVersion),
                        contentDescription = m.name,
                        contentScale = ContentScale.Fit,
                        modifier = Modifier.fillMaxSize(),
                    )
                }
            }

            val context = LocalContext.current
            var showInfo by remember(item.id) { mutableStateOf(false) }
            val scope = rememberCoroutineScope()
            // Top: close on the left; looking at and sharing the item on the right.
            Row(
                Modifier.align(Alignment.TopCenter).fillMaxWidth()
                    .background(Brush.verticalGradient(listOf(Color(0x99000000), Color.Transparent)))
                    .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Top + WindowInsetsSides.Horizontal))
                    .padding(4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                IconButton(onClick = onDismiss) {
                    Icon(Icons.Default.Close, contentDescription = "Close", tint = Color.White)
                }
                Spacer(Modifier.weight(1f))
                IconButton(onClick = { showInfo = !showInfo }) {
                    Icon(Icons.Default.Info, contentDescription = "Info", tint = Color.White)
                }
                IconButton(onClick = {
                    // Download the actual file and hand it to the share sheet.
                    scope.launch {
                        try {
                            val heic = item.ext.equals(".heic", true) || item.ext.equals(".heif", true)
                            val url = Urls.full(serverUrl, item.id, asJpeg = heic)
                            val rawName = if (heic) item.name.replace(Regex("\\.hei[cf]$", RegexOption.IGNORE_CASE), ".jpg") else item.name
                            val safeName = java.io.File(rawName).name.takeIf { it.isNotBlank() && it != "." && it != ".." } ?: "${item.id}.bin"
                            val file = withContext(kotlinx.coroutines.Dispatchers.IO) {
                                val dir = java.io.File(context.cacheDir, "share").apply { mkdirs() }
                                val f = java.io.File(dir, safeName)
                                require(f.canonicalPath.startsWith(dir.canonicalPath + java.io.File.separator)) {
                                    "invalid filename"
                                }
                                val req = okhttp3.Request.Builder().url(url).build()
                                PhotoApi.sharedClient.newCall(req).execute().use { resp ->
                                    if (!resp.isSuccessful) throw java.io.IOException("HTTP ${resp.code}")
                                    val body = resp.body ?: throw java.io.IOException("empty body")
                                    body.byteStream().use { input ->
                                        f.outputStream().use { input.copyTo(it) }
                                    }
                                }
                                f
                            }
                            val uri = androidx.core.content.FileProvider.getUriForFile(
                                context, "com.buildapp.photos.fileprovider", file)
                            val mime = item.mime
                                ?: if (item.kind == "video") "video/*" else "image/*"
                            val send = Intent(Intent.ACTION_SEND).apply {
                                type = if (heic) "image/jpeg" else mime
                                putExtra(Intent.EXTRA_STREAM, uri)
                                clipData = android.content.ClipData.newRawUri("", uri)
                                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                            }
                            context.startActivity(Intent.createChooser(send, "Share via").apply {
                                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                            })
                        } catch (e: Exception) {
                            android.widget.Toast.makeText(context, "Share failed: ${e.message}", android.widget.Toast.LENGTH_SHORT).show()
                        }
                    }
                }) {
                    Icon(Icons.Default.Share, contentDescription = "Share", tint = Color.White)
                }
                IconButton(onClick = { onToggleFavorite(item) }) {
                    Icon(
                        if (item.favorite == 1) Icons.Default.Favorite else Icons.Default.FavoriteBorder,
                        contentDescription = "Favorite",
                        tint = if (item.favorite == 1) Color(0xFFE91E63) else Color.White,
                    )
                }
            }
            // Bottom: what can be done to the item, spread over the width and
            // wrapped onto a second line rather than cut off: one row of eleven
            // buttons ran past the edge of a phone, taking Trash with it.
            FlowRow(
                Modifier.align(Alignment.BottomCenter).fillMaxWidth()
                    .background(Brush.verticalGradient(listOf(Color.Transparent, Color(0x99000000))))
                    .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Bottom + WindowInsetsSides.Horizontal))
                    .padding(4.dp),
                horizontalArrangement = Arrangement.SpaceEvenly,
            ) {
                if (onAddToAlbum != null && item.trashedAt == null) {
                    IconButton(onClick = { onAddToAlbum(item) }) {
                        Icon(Icons.Default.AddToPhotos, contentDescription = "Add to album", tint = Color.White)
                    }
                }
                if (onMove != null && item.trashedAt == null) {
                    IconButton(onClick = { onMove(item) }) {
                        Icon(Icons.Default.DriveFileMove, contentDescription = "Move to folder", tint = Color.White)
                    }
                }
                if (onLock != null && item.trashedAt == null) {
                    IconButton(onClick = { onLock(item); onDismiss() }) {
                        Icon(if (lockedView) Icons.Default.LockOpen else Icons.Default.Lock,
                            contentDescription = if (lockedView) "Unlock" else "Move to Locked folder", tint = Color.White)
                    }
                }
                if (item.trashedAt != null) {
                    IconButton(onClick = { onRestore(item); onDismiss() }) {
                        Icon(Icons.Default.Restore, contentDescription = "Restore", tint = Color.White)
                    }
                } else {
                    if (item.kind == "photo" && canDelete) {
                        IconButton(onClick = { onEdit(item) }) {
                            Icon(Icons.Default.Edit, contentDescription = "Edit", tint = Color.White)
                        }
                        IconButton(onClick = { onRotate(item) }) {
                            Icon(Icons.Default.RotateRight, contentDescription = "Rotate", tint = Color.White)
                        }
                    }
                    IconButton(onClick = { onArchive(item); onDismiss() }) {
                        Icon(
                            if (item.archived == 1) Icons.Default.Unarchive else Icons.Default.Archive,
                            contentDescription = "Archive",
                            tint = Color.White,
                        )
                    }
                    if (canDelete) IconButton(onClick = { onTrash(item); onDismiss() }) {
                        Icon(Icons.Default.Delete, contentDescription = "Trash", tint = Color.White)
                    }
                }
            }
            if (showInfo) {
                // The list API omits GPS/camera columns — fetch the full record.
                var detail by remember(item.id) { mutableStateOf(item) }
                androidx.compose.runtime.LaunchedEffect(item.id) {
                    try {
                        detail = com.buildapp.photos.api.PhotoApi.create(serverUrl).meta(item.id)
                            .copy(favorite = item.favorite)
                    } catch (_: Exception) {}
                }
                Column(
                    Modifier
                        .align(Alignment.BottomStart)
                        .windowInsetsPadding(WindowInsets.safeDrawing)
                        .padding(start = 16.dp, end = 16.dp, top = 16.dp, bottom = 72.dp)   // above the action bar
                        .background(Color(0xDD16161A), RoundedCornerShape(12.dp))
                        .padding(16.dp),
                ) {
                    val rows = buildList {
                        add("Name" to detail.name)
                        detail.takenAt?.takeIf { it > 0 }?.let {
                            add("Taken" to java.text.SimpleDateFormat("MMM d, yyyy h:mm a", java.util.Locale.getDefault())
                                .format(java.util.Date((it * 1000).toLong())))
                        } ?: add("Taken" to "Date unknown")
                        val cam = listOfNotNull(detail.cameraMake, detail.cameraModel).joinToString(" ")
                        if (cam.isNotBlank()) add("Camera" to cam)
                        val ex = detail.exposure.orEmpty()
                        ex["lens"]?.let { add("Lens" to it) }
                        ex["aperture"]?.let { add("Aperture" to it) }
                        ex["shutter"]?.let { add("Shutter" to it) }
                        ex["iso"]?.let { add("ISO" to it) }
                        ex["focal_length"]?.let { add("Focal length" to it) }
                        ex["exposure_bias"]?.let { add("Exposure bias" to it) }
                        ex["flash"]?.let { add("Flash" to it) }
                        val vi = detail.video.orEmpty()
                        vi["duration"]?.let { add("Duration" to it) }
                        vi["codec"]?.let { add("Codec" to it) }
                        vi["frame_rate"]?.let { add("Frame rate" to it) }
                        vi["bitrate"]?.let { add("Bitrate" to it) }
                        if (detail.width != null && detail.height != null) add("Resolution" to "${detail.width} × ${detail.height}")
                        detail.size?.let { add("Size" to if (it >= 1_000_000) "%.1f MB".format(it / 1e6) else "${it / 1000} KB") }
                        add("Type" to "${detail.kind} · ${detail.ext.removePrefix(".").uppercase()}")
                        detail.album?.let { add("Folder" to it) }
                        detail.sourceFolder?.let { add("Phone folder" to it) }
                        detail.sourceDevice?.let { add("Backed up from" to it) }
                        detail.place?.let { add("Place" to it) }
                        if (detail.lat != null && detail.lng != null)
                            add("Location" to "%.5f, %.5f".format(detail.lat, detail.lng))
                    }
                    rows.forEach { (k, v) ->
                        Row(Modifier.padding(vertical = 3.dp)) {
                            Text(k, color = Color(0xFF9A9AA2), fontSize = 13.sp,
                                modifier = Modifier.widthIn(min = 90.dp))
                            Text(v, color = Color.White, fontSize = 13.sp)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun VideoPlayer(url: String) {
    val context = LocalContext.current
    val exoPlayer = remember(url) {
        // The session header must ride along on video requests too.
        val http = androidx.media3.datasource.DefaultHttpDataSource.Factory()
            .setDefaultRequestProperties(com.buildapp.photos.api.Auth.headers(url))
            .setAllowCrossProtocolRedirects(true)
        ExoPlayer.Builder(context)
            .setMediaSourceFactory(androidx.media3.exoplayer.source.DefaultMediaSourceFactory(http))
            .build().apply {
            setMediaItem(ExoMediaItem.fromUri(url))
            prepare()
            playWhenReady = true
        }
    }
    DisposableEffect(url) { onDispose { exoPlayer.release() } }
    AndroidView(
        factory = { ctx ->
            PlayerView(ctx).apply {
                player = exoPlayer
                useController = true
                layoutParams = ViewGroup.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.MATCH_PARENT,
                )
            }
        },
        update = { it.player = exoPlayer },
        modifier = Modifier.fillMaxSize(),
    )
}
