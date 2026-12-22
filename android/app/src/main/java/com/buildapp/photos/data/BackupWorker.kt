package com.buildapp.photos.data

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.pm.ServiceInfo
import android.provider.MediaStore
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.work.ForegroundInfo
import androidx.core.content.ContextCompat
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.Data
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.util.concurrent.TimeUnit

/**
 * Backs up the chosen device folders to the server.
 *
 * Three triggers share this worker: a 15-minute periodic sweep, a one-shot
 * "content changed" job that fires when MediaStore gains a new photo, and the
 * manual "Back up now" button. What to send is decided by [BackupPlanner]
 * from MediaStore + the [UploadLedger]; the server's /api/upload/check lets
 * a reinstalled app skip everything the library already holds.
 */
class BackupWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {

    override suspend fun doWork(): Result =
        // One run at a time. The 15-minute sweep, the new-photo trigger and
        // "Back up now" can all fire within a minute; unserialised they each
        // re-planned the same roll and pre-flighted it three times over.
        // Waiting (not skipping) so a "Back up now" that replaced a running
        // job still runs once the cancelled one has let go.
        runLock.withLock { runOnce() }

    private suspend fun runOnce(): Result = withContext(Dispatchers.IO) {
        val ctx = applicationContext
        val settings = SettingsRepository(ctx)
        val prefs = settings.backup.first()
        val serverUrl = settings.serverUrl.first()
        val manual = inputData.getBoolean(KEY_MANUAL, false)
        val fromTrigger = inputData.getBoolean(KEY_TRIGGER, false)
        val now = System.currentTimeMillis() / 1000
        if (!prefs.enabled && !manual) return@withContext Result.success()
        if (!hasMediaPermission(ctx)) {
            settings.setBackupStatus(now, "Photos permission not granted", -1)
            return@withContext Result.failure()
        }

        val cr = ctx.contentResolver
        val buckets = prefs.bucketIds ?: BackupPlanner.defaultBuckets(DeviceMedia.buckets(cr))
        val options = BackupOptions(bucketIds = buckets, includeVideos = prefs.includeVideos)
        val ledger = UploadLedger.get(ctx)
        val already = ledger.uploadedIds(serverUrl)
        val plan = BackupPlanner.plan(DeviceMedia.items(cr, buckets, prefs.includeVideos), already, options)
        // Progress counts the whole roll, not just this run: Android ends a
        // background run after about ten minutes and the next one would
        // otherwise restart the status card at 0 / <remaining>.
        val base = already.size
        if (plan.isEmpty()) {
            settings.setBackupStatus(now, "Up to date", 0)
            rearmTrigger(ctx, prefs, fromTrigger)
            return@withContext Result.success()
        }

        var done = 0
        var sent = 0
        var dups = 0
        var failed = 0
        var refused = 0
        // A backlog of any size runs as a foreground data-sync job with a
        // progress notification. Without it Android stops the job a couple
        // of minutes after the screen goes off and defers the next run to a
        // maintenance window half an hour later (observed on a Galaxy).
        // Starting one from the background is refused on Android 12+; then
        // the run just continues as a plain background job.
        val foreground = plan.size >= FOREGROUND_MIN_ITEMS && try {
            setForeground(foregroundInfo(base, base + plan.size))
            true
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (_: Exception) {
            false
        }
        suspend fun progress() {
            setProgress(workDataOf(
                KEY_DONE to base + done, KEY_TOTAL to base + plan.size, KEY_SENT to sent, KEY_DUPS to dups, KEY_FAILED to failed,
            ))
            if (foreground) notify(base + done, base + plan.size)
        }
        progress()

        // Pre-flight: anything the server already has is ledgered without
        // moving a byte. If the check itself fails we just upload; the server
        // de-duplicates on its side too.
        val remaining = ArrayList<DeviceItem>(plan.size)
        for (chunk in plan.chunked(200)) {
            if (isStopped) break
            // One small read per file (first 1 MiB + last 64 KiB) so the
            // server can match by content: a renamed copy or a photo that
            // reached the library another way is skipped, and a new file that
            // happens to share a name and size is not.
            val exists = Uploader.check(serverUrl, chunk.map {
                val uri = Uri.parse(it.uri)
                // Real size alongside the hash: the name+size fallback on the
                // server must not be fed a stale MediaStore size either.
                val real = runCatching {
                    ctx.contentResolver.openFileDescriptor(Originals.uri(ctx, uri), "r")!!.use { pfd -> pfd.statSize }
                }.getOrNull()?.takeIf { s -> s > 0 } ?: it.size
                Uploader.CheckFile(it.name, real, ContentHash.of(ctx, uri))
            }).getOrNull()
            if (exists == null || exists.size != chunk.size) {
                remaining += chunk
                continue
            }
            chunk.forEachIndexed { i, item ->
                if (exists[i]) {
                    ledger.markUploaded(serverUrl, item, null, duplicate = true)
                    dups++
                    done++
                } else remaining += item
            }
            // After a reinstall the pre-flight covers the whole camera roll
            // and takes minutes; report after every chunk so the status card
            // does not sit at 0/N until it ends.
            progress()
        }
        progress()

        var consecutiveFailures = 0
        for (item in remaining) {
            if (isStopped) break
            val uri = Uri.parse(item.uri)
            val r = Uploader.uploadOne(ctx, serverUrl, uri, item.name, item.size, cr.getType(uri), folder = item.bucketName)
            done++
            if (r.ok) {
                consecutiveFailures = 0
                ledger.markUploaded(serverUrl, item, r.serverId, r.duplicate)
                if (r.duplicate) dups++ else sent++
            } else if (r.permanent) {
                // The server will never take it (a RAW file, one over the
                // size limit): record it so it is not re-sent every run, and
                // do not let a run of them stop the backup of everything else.
                ledger.markUploaded(serverUrl, item, null, duplicate = false)
                refused++
            } else {
                failed++
                // A server that is down fails every file the same way; stop
                // hammering it and let WorkManager's backoff retry later.
                if (++consecutiveFailures >= 5) break
            }
            if (done % 5 == 0) progress()
        }
        progress()

        val pending = plan.size - done + failed
        val summary = buildString {
            append("Sent $sent")
            if (dups > 0) append(", $dups already on server")
            if (refused > 0) append(", $refused not accepted by the server")
            if (failed > 0) append(", $failed failed")
            if (pending > 0 && failed == 0) append(", $pending waiting")
        }
        settings.setBackupStatus(System.currentTimeMillis() / 1000, summary, pending)
        rearmTrigger(ctx, prefs, fromTrigger)
        if (pending > 0 && !isStopped) Result.retry() else Result.success()
    }

    /**
     * Content-URI triggers are one-shot, so the trigger job re-arms itself.
     * Only the trigger run does this: REPLACE from inside would cancel the
     * running job (itself), so it appends the next one behind it instead,
     * and the periodic/manual runs leave the pending trigger job alone.
     */
    private fun rearmTrigger(ctx: Context, prefs: BackupPrefs, fromTrigger: Boolean) {
        if (prefs.enabled && fromTrigger) {
            scheduleContentTrigger(ctx, prefs.wifiOnly, ExistingWorkPolicy.APPEND_OR_REPLACE)
        }
    }

    override suspend fun getForegroundInfo(): ForegroundInfo = foregroundInfo(0, 0)

    private fun foregroundInfo(done: Int, total: Int): ForegroundInfo {
        val notif = buildNotification(done, total)
        return if (Build.VERSION.SDK_INT >= 29)
            ForegroundInfo(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        else ForegroundInfo(NOTIF_ID, notif)
    }

    private fun buildNotification(done: Int, total: Int): android.app.Notification {
        val ctx = applicationContext
        if (Build.VERSION.SDK_INT >= 26) {
            val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            if (nm.getNotificationChannel(CHANNEL) == null) {
                nm.createNotificationChannel(
                    NotificationChannel(CHANNEL, "Backup progress", NotificationManager.IMPORTANCE_LOW))
            }
        }
        return NotificationCompat.Builder(ctx, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_sys_upload)
            .setContentTitle("Backing up photos")
            .setContentText(if (total > 0) "$done / $total" else "Checking for new photos…")
            .setProgress(total, done, total == 0)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .build()
    }

    private fun notify(done: Int, total: Int) {
        try {
            NotificationManagerCompat.from(applicationContext).notify(NOTIF_ID, buildNotification(done, total))
        } catch (_: SecurityException) {
            // POST_NOTIFICATIONS not granted: the job still runs, just quietly.
        }
    }

    companion object {
        private val runLock = Mutex()
        private const val CHANNEL = "backup"
        private const val NOTIF_ID = 4101
        private const val FOREGROUND_MIN_ITEMS = 10
        const val WORK_NAME = "chitra-backup"
        const val WORK_NOW = "chitra-backup-now"
        const val WORK_TRIGGER = "chitra-backup-trigger"
        const val KEY_MANUAL = "manual"
        const val KEY_TRIGGER = "trigger"
        const val KEY_DONE = "done"
        const val KEY_TOTAL = "total"
        const val KEY_SENT = "sent"
        const val KEY_DUPS = "dups"
        const val KEY_FAILED = "failed"

        fun hasMediaPermission(ctx: Context): Boolean {
            fun granted(p: String) = ContextCompat.checkSelfPermission(ctx, p) == PackageManager.PERMISSION_GRANTED
            return when {
                Build.VERSION.SDK_INT >= 34 ->
                    granted(Manifest.permission.READ_MEDIA_IMAGES) || granted(Manifest.permission.READ_MEDIA_VIDEO) ||
                        granted(Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED)
                Build.VERSION.SDK_INT >= 33 ->
                    granted(Manifest.permission.READ_MEDIA_IMAGES) || granted(Manifest.permission.READ_MEDIA_VIDEO)
                else -> granted(Manifest.permission.READ_EXTERNAL_STORAGE)
            }
        }

        fun requiredPermissions(): Array<String> = when {
            // Notifications are for the foreground backup's progress; the
            // backup runs without them if the user declines.
            // ACCESS_MEDIA_LOCATION: without it Android 10+ strips GPS from
            // every photo the backup reads (see Originals).
            Build.VERSION.SDK_INT >= 33 -> arrayOf(
                Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VIDEO,
                Manifest.permission.ACCESS_MEDIA_LOCATION, Manifest.permission.POST_NOTIFICATIONS,
            )
            Build.VERSION.SDK_INT >= 29 -> arrayOf(
                Manifest.permission.READ_EXTERNAL_STORAGE, Manifest.permission.ACCESS_MEDIA_LOCATION,
            )
            else -> arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE)
        }

        private fun network(wifiOnly: Boolean) = if (wifiOnly) NetworkType.UNMETERED else NetworkType.CONNECTED

        /** Periodic sweep + content-change trigger + an immediate first pass. */
        fun schedule(context: Context, wifiOnly: Boolean) {
            val wm = WorkManager.getInstance(context)
            val periodic = PeriodicWorkRequestBuilder<BackupWorker>(15, TimeUnit.MINUTES)
                .setConstraints(
                    Constraints.Builder()
                        .setRequiredNetworkType(network(wifiOnly))
                        .setRequiresBatteryNotLow(true)
                        .build(),
                )
                .setInitialDelay(15, TimeUnit.MINUTES)
                .build()
            wm.enqueueUniquePeriodicWork(WORK_NAME, ExistingPeriodicWorkPolicy.UPDATE, periodic)
            scheduleContentTrigger(context, wifiOnly)
            runNow(context, wifiOnly = wifiOnly)
        }

        /** One-shot job that fires when MediaStore gains new images/videos. */
        fun scheduleContentTrigger(
            context: Context,
            wifiOnly: Boolean,
            policy: ExistingWorkPolicy = ExistingWorkPolicy.REPLACE,
        ) {
            val req = OneTimeWorkRequestBuilder<BackupWorker>()
                .setInputData(Data.Builder().putBoolean(KEY_TRIGGER, true).build())
                .setConstraints(
                    Constraints.Builder()
                        .setRequiredNetworkType(network(wifiOnly))
                        .addContentUriTrigger(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, true)
                        .addContentUriTrigger(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, true)
                        .setTriggerContentUpdateDelay(20, TimeUnit.SECONDS)
                        .setTriggerContentMaxDelay(10, TimeUnit.MINUTES)
                        .build(),
                )
                .build()
            WorkManager.getInstance(context).enqueueUniqueWork(WORK_TRIGGER, policy, req)
        }

        /** "Back up now": ignores the Wi-Fi-only preference unless asked to keep it. */
        fun runNow(context: Context, wifiOnly: Boolean = false) {
            val req = OneTimeWorkRequestBuilder<BackupWorker>()
                .setInputData(Data.Builder().putBoolean(KEY_MANUAL, true).build())
                .setConstraints(Constraints.Builder().setRequiredNetworkType(network(wifiOnly)).build())
                .build()
            WorkManager.getInstance(context).enqueueUniqueWork(WORK_NOW, ExistingWorkPolicy.REPLACE, req)
        }

        fun cancel(context: Context) {
            val wm = WorkManager.getInstance(context)
            wm.cancelUniqueWork(WORK_NAME)
            wm.cancelUniqueWork(WORK_TRIGGER)
            wm.cancelUniqueWork(WORK_NOW)
        }
    }
}
