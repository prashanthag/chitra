package com.buildapp.photos.data

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.stringSetPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.map

val Context.settingsDataStore: DataStore<Preferences> by preferencesDataStore(name = "settings")

object SettingsKeys {
    val SERVER_URL = stringPreferencesKey("server_url")
    val SESSION_TOKEN = stringPreferencesKey("session_token")
    val USER_NAME = stringPreferencesKey("user_name")
    val SESSION_ORIGIN = stringPreferencesKey("session_origin")   // the address that issued the token
    val BACKUP_ENABLED = booleanPreferencesKey("backup_enabled")
    val BACKUP_LAST_ID = longPreferencesKey("backup_last_id")   // legacy cursor, unused
    val BACKUP_BUCKETS = stringSetPreferencesKey("backup_buckets")
    val BACKUP_BUCKETS_SET = booleanPreferencesKey("backup_buckets_set")
    val BACKUP_VIDEOS = booleanPreferencesKey("backup_videos")
    val BACKUP_WIFI_ONLY = booleanPreferencesKey("backup_wifi_only")
    val BACKUP_LAST_RUN = longPreferencesKey("backup_last_run")
    val BACKUP_LAST_RESULT = stringPreferencesKey("backup_last_result")
    val BACKUP_PENDING = intPreferencesKey("backup_pending")
}

/** Everything the backup worker and the Settings screen share. */
data class BackupPrefs(
    val enabled: Boolean = false,
    /** null = the user never chose; the worker falls back to the Camera folder. */
    val bucketIds: Set<Long>? = null,
    val includeVideos: Boolean = true,
    val wifiOnly: Boolean = true,
    val lastRun: Long = 0L,
    val lastResult: String = "",
    val pending: Int = -1,
)

class SettingsRepository(private val context: Context) {
    /** Always a usable address: stored values are normalised on the way out too. */
    val serverUrl: Flow<String> = context.settingsDataStore.data.map { prefs ->
        com.buildapp.photos.api.ServerUrl.normalize(prefs[SettingsKeys.SERVER_URL]) ?: DEFAULT_SERVER_URL
    }
    val sessionToken: Flow<String?> = context.settingsDataStore.data.map { it[SettingsKeys.SESSION_TOKEN] }
    val userName: Flow<String?> = context.settingsDataStore.data.map { it[SettingsKeys.USER_NAME] }

    /** The address the stored token was issued by (older installs: the current address). */
    val sessionOrigin: Flow<String?> = context.settingsDataStore.data.map {
        it[SettingsKeys.SESSION_ORIGIN]
            ?: com.buildapp.photos.api.ServerUrl.normalize(it[SettingsKeys.SERVER_URL]) ?: DEFAULT_SERVER_URL
    }

    /** Signs in to (or, with null, out of) the current server address. */
    suspend fun setSession(token: String?, userName: String?) {
        var origin: String? = null
        context.settingsDataStore.edit {
            origin = if (token == null) null
                else com.buildapp.photos.api.ServerUrl.normalize(it[SettingsKeys.SERVER_URL]) ?: DEFAULT_SERVER_URL
            if (token == null) it.remove(SettingsKeys.SESSION_TOKEN) else it[SettingsKeys.SESSION_TOKEN] = token
            if (userName == null) it.remove(SettingsKeys.USER_NAME) else it[SettingsKeys.USER_NAME] = userName
            if (origin == null) it.remove(SettingsKeys.SESSION_ORIGIN) else it[SettingsKeys.SESSION_ORIGIN] = origin!!
        }
        com.buildapp.photos.api.Auth.origin = origin
        com.buildapp.photos.api.Auth.token = token
    }

    val backupEnabled: Flow<Boolean> = context.settingsDataStore.data.map {
        it[SettingsKeys.BACKUP_ENABLED] ?: false
    }
    val backupLastId: Flow<Long> = context.settingsDataStore.data.map {
        it[SettingsKeys.BACKUP_LAST_ID] ?: 0L
    }
    val backup: Flow<BackupPrefs> = context.settingsDataStore.data.map { p ->
        BackupPrefs(
            enabled = p[SettingsKeys.BACKUP_ENABLED] ?: false,
            bucketIds = if (p[SettingsKeys.BACKUP_BUCKETS_SET] == true)
                (p[SettingsKeys.BACKUP_BUCKETS] ?: emptySet()).mapNotNull { it.toLongOrNull() }.toSet()
            else null,
            includeVideos = p[SettingsKeys.BACKUP_VIDEOS] ?: true,
            wifiOnly = p[SettingsKeys.BACKUP_WIFI_ONLY] ?: true,
            lastRun = p[SettingsKeys.BACKUP_LAST_RUN] ?: 0L,
            lastResult = p[SettingsKeys.BACKUP_LAST_RESULT] ?: "",
            pending = p[SettingsKeys.BACKUP_PENDING] ?: -1,
        )
    }

    /** Stores the normalised address; false (nothing stored) when it is not one. */
    suspend fun setServerUrl(url: String): Boolean {
        val normalized = com.buildapp.photos.api.ServerUrl.normalize(url) ?: return false
        var signedOut = false
        context.settingsDataStore.edit {
            val origin = it[SettingsKeys.SESSION_ORIGIN]
                ?: com.buildapp.photos.api.ServerUrl.normalize(it[SettingsKeys.SERVER_URL]) ?: DEFAULT_SERVER_URL
            // A session belongs to the server that issued it: another address
            // must never receive it, so switching servers signs out.
            if (it[SettingsKeys.SESSION_TOKEN] != null && origin != normalized) {
                it.remove(SettingsKeys.SESSION_TOKEN); it.remove(SettingsKeys.USER_NAME); it.remove(SettingsKeys.SESSION_ORIGIN)
                signedOut = true
            }
            it[SettingsKeys.SERVER_URL] = normalized
        }
        if (signedOut) {
            com.buildapp.photos.api.Auth.token = null
            com.buildapp.photos.api.Auth.origin = null
        }
        return true
    }

    suspend fun setBackupEnabled(enabled: Boolean) {
        context.settingsDataStore.edit { it[SettingsKeys.BACKUP_ENABLED] = enabled }
    }

    suspend fun setBackupLastId(id: Long) {
        context.settingsDataStore.edit { it[SettingsKeys.BACKUP_LAST_ID] = id }
    }

    suspend fun setBackupBuckets(ids: Set<Long>) {
        context.settingsDataStore.edit {
            it[SettingsKeys.BACKUP_BUCKETS] = ids.map { id -> id.toString() }.toSet()
            it[SettingsKeys.BACKUP_BUCKETS_SET] = true
        }
    }

    /**
     * Read-modify-write of the folder set inside one DataStore transaction, so
     * two quick toggles cannot both read the old set and overwrite each other.
     * [transform] receives null while no set has been chosen yet.
     */
    suspend fun updateBackupBuckets(transform: (Set<Long>?) -> Set<Long>) {
        context.settingsDataStore.edit {
            val cur = if (it[SettingsKeys.BACKUP_BUCKETS_SET] == true)
                (it[SettingsKeys.BACKUP_BUCKETS] ?: emptySet()).mapNotNull { s -> s.toLongOrNull() }.toSet()
            else null
            it[SettingsKeys.BACKUP_BUCKETS] = transform(cur).map { id -> id.toString() }.toSet()
            it[SettingsKeys.BACKUP_BUCKETS_SET] = true
        }
    }

    suspend fun setBackupVideos(on: Boolean) {
        context.settingsDataStore.edit { it[SettingsKeys.BACKUP_VIDEOS] = on }
    }

    suspend fun setBackupWifiOnly(on: Boolean) {
        context.settingsDataStore.edit { it[SettingsKeys.BACKUP_WIFI_ONLY] = on }
    }

    suspend fun setBackupStatus(lastRun: Long, result: String, pending: Int) {
        context.settingsDataStore.edit {
            it[SettingsKeys.BACKUP_LAST_RUN] = lastRun
            it[SettingsKeys.BACKUP_LAST_RESULT] = result
            it[SettingsKeys.BACKUP_PENDING] = pending
        }
    }

    companion object {
        const val DEFAULT_SERVER_URL = "http://192.168.68.74:8000"
    }
}
