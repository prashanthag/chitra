package com.buildapp.photos.api

import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.logging.HttpLoggingInterceptor
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query
import java.util.concurrent.TimeUnit

interface PhotoApi {
    @GET("api/health")
    suspend fun health(): Health

    // Accounts and the Locked folder
    @GET("api/auth/state")
    suspend fun authState(): AuthState

    @POST("api/login")
    suspend fun login(@retrofit2.http.Body body: LoginBody): LoginResp

    @POST("api/logout")
    suspend fun logout(): OkResp

    @GET("api/users")
    suspend fun users(): List<User>

    @POST("api/users")
    suspend fun createUser(@retrofit2.http.Body body: NewUserBody): Map<String, kotlinx.serialization.json.JsonElement>

    @retrofit2.http.DELETE("api/users/{id}")
    suspend fun deleteUser(@Path("id") id: Int): OkResp

    @POST("api/locked/unlock")
    suspend fun unlockLocked(@retrofit2.http.Body body: PasswordBody): Map<String, kotlinx.serialization.json.JsonElement>

    @POST("api/locked/lock")
    suspend fun lockLocked(): OkResp

    @POST("api/media/lock")
    suspend fun lockMedia(@retrofit2.http.Body body: IdsBody): LockResp

    @POST("api/media/unlock")
    suspend fun unlockMedia(@retrofit2.http.Body body: IdsBody): LockResp

    @POST("api/user_albums/{id}/lock")
    suspend fun lockUserAlbum(@Path("id") id: Int): OkResp

    /** Move items into another folder album (files move on disk, ids stay). */
    @POST("api/media/move")
    suspend fun moveMedia(@retrofit2.http.Body body: MoveBody): MoveResp

    /** Lock every item of a folder album (library folder or phone folder). */
    @POST("api/albums/lock")
    suspend fun lockFolderAlbum(@retrofit2.http.Body body: FolderLockBody): LockResp

    @POST("api/user_albums/{id}/unlock")
    suspend fun unlockUserAlbum(@Path("id") id: Int): OkResp

    @GET("api/media/{id}")
    suspend fun meta(@retrofit2.http.Path("id") id: String): MediaItem

    @GET("api/media")
    suspend fun media(
        @Query("page") page: Int,
        @Query("per_page") perPage: Int = 60,
        @Query("kind") kind: String? = null,
        @Query("album") album: String? = null,
        /** Phone folder inside the uploads album (see Album.folder). */
        @Query("folder") folder: String? = null,
        @Query("q") q: String? = null,
        @Query("favorites") favorites: Int? = null,
        @Query("year") year: Int? = null,
        @Query("month") month: Int? = null,
        @Query("trashed") trashed: Int? = null,
        @Query("archived") archived: Int? = null,
        @Query("dated") dated: Int? = null,
        @Query("undated") undated: Int? = null,
        /** 1 = my Locked folder (the session must be unlocked first). */
        @Query("locked") locked: Int? = null,
        /** "added" = newest upload first (Recently uploaded); default is capture date. */
        @Query("sort") sort: String? = null,
    ): MediaPage

    @GET("api/albums")
    suspend fun albums(): List<Album>

    // Manual albums
    @GET("api/user_albums")
    suspend fun userAlbums(@Query("media_id") mediaId: String? = null): List<UserAlbum>

    @POST("api/user_albums")
    suspend fun createUserAlbum(@retrofit2.http.Body body: NewAlbumBody): UserAlbumResp

    @GET("api/user_albums/{id}/media")
    suspend fun userAlbumMedia(@Path("id") id: Int): List<MediaItem>

    @POST("api/user_albums/{id}/items")
    suspend fun addToUserAlbum(@Path("id") id: Int, @retrofit2.http.Body body: IdsBody): UserAlbumResp

    @retrofit2.http.HTTP(method = "DELETE", path = "api/user_albums/{id}/items", hasBody = true)
    suspend fun removeFromUserAlbum(@Path("id") id: Int, @retrofit2.http.Body body: IdsBody): UserAlbumResp

    @retrofit2.http.DELETE("api/user_albums/{id}")
    suspend fun deleteUserAlbum(@Path("id") id: Int): OkResp

    @POST("api/user_albums/{id}/share")
    suspend fun shareUserAlbum(@Path("id") id: Int): AlbumShareResp

    @GET("api/timeline")
    suspend fun timeline(): List<TimelineBucket>

    @GET("api/memories")
    suspend fun memories(): Memories

    @GET("api/search_semantic")
    suspend fun searchSemantic(
        @Query("q") q: String,
        @Query("top_k") topK: Int = 80,
    ): MediaPage

    @GET("api/clusters")
    suspend fun clusters(): List<Cluster>

    @GET("api/clusters/{id}/media")
    suspend fun clusterMedia(@Path("id") id: Int): List<MediaItem>

    @GET("api/faces/status")
    suspend fun facesStatus(): FacesStatus

    @GET("api/persons")
    suspend fun persons(): List<Person>

    /** {"ok": true, "scan": {...}}: an object, not a map of strings. */
    @POST("api/rescan")
    suspend fun rescan(): Map<String, kotlinx.serialization.json.JsonElement>

    @POST("api/media/{id}/favorite")
    suspend fun toggleFavorite(@Path("id") id: String): FavoriteResp

    @POST("api/media/{id}/trash")
    suspend fun trash(@Path("id") id: String): Map<String, kotlinx.serialization.json.JsonElement>

    @POST("api/media/{id}/restore")
    suspend fun restore(@Path("id") id: String): Map<String, kotlinx.serialization.json.JsonElement>

    @POST("api/media/{id}/archive")
    suspend fun archive(@Path("id") id: String): Map<String, kotlinx.serialization.json.JsonElement>

    @POST("api/media/{id}/rotate")
    suspend fun rotate(
        @Path("id") id: String,
        @Query("degrees") degrees: Int = 90,
    ): Map<String, kotlinx.serialization.json.JsonElement>

    @POST("api/media/{id}/share")
    suspend fun share(@Path("id") id: String): ShareResp

    @retrofit2.http.HTTP(method = "POST", path = "api/media/{id}/edit", hasBody = true)
    suspend fun edit(
        @Path("id") id: String,
        // Without @JvmSuppressWildcards Kotlin emits Map<String, ? extends
        // JsonElement>, which Retrofit refuses to build: every edit threw.
        @retrofit2.http.Body params: Map<String, @JvmSuppressWildcards kotlinx.serialization.json.JsonElement>,
    ): Map<String, kotlinx.serialization.json.JsonElement>

    @POST("api/media/{id}/revert")
    suspend fun revert(@Path("id") id: String): Map<String, kotlinx.serialization.json.JsonElement>

    @GET("api/locations")
    suspend fun locations(): List<LocationItem>

    companion object {
        private val sharedJson = Json {
            ignoreUnknownKeys = true
            explicitNulls = false
            coerceInputValues = true
            // Without this, a property equal to its default is omitted from the
            // body. NewUserBody(role = "member") sent nothing, and the server
            // read the absent field as admin.
            encodeDefaults = true
        }

        val sharedClient: OkHttpClient by lazy {
            OkHttpClient.Builder()
                .addInterceptor(Auth.interceptor)
                .connectTimeout(10, TimeUnit.SECONDS)
                .readTimeout(60, TimeUnit.SECONDS)
                .build()
        }

        fun create(baseUrl: String): PhotoApi {
            val baseNormalized = if (baseUrl.endsWith("/")) baseUrl else "$baseUrl/"
            return Retrofit.Builder()
                .baseUrl(baseNormalized)
                .client(sharedClient)
                .addConverterFactory(sharedJson.asConverterFactory("application/json".toMediaType()))
                .build()
                .create(PhotoApi::class.java)
        }
    }
}

object Urls {
    /**
     * Thumb URL. With a version the server marks the response immutable and
     * Coil never re-fetches, so only pass one that came from the server
     * (edit_version); a caller that has no version gets the short-lived
     * unversioned URL instead of pinning "?v=0" forever.
     */
    fun thumb(baseUrl: String, id: String, version: Int? = null, w: Int? = null): String {
        val q = listOfNotNull(version?.let { "v=$it" }, w?.let { "w=$it" })
        return (if (baseUrl.endsWith("/")) baseUrl else "$baseUrl/") + "api/media/$id/thumb" +
            (if (q.isEmpty()) "" else "?" + q.joinToString("&"))
    }

    /** Viewer-sized (2048px) JPEG of a photo, cached and versioned like a thumb. */
    fun preview(baseUrl: String, id: String, version: Int? = null): String =
        (if (baseUrl.endsWith("/")) baseUrl else "$baseUrl/") + "api/media/$id/preview" +
            (if (version != null) "?v=$version" else "")

    fun full(baseUrl: String, id: String, asJpeg: Boolean = false, version: String? = null): String {
        val base = if (baseUrl.endsWith("/")) baseUrl else "$baseUrl/"
        val query = listOfNotNull(if (asJpeg) "as=jpeg" else null, version?.let { "v=$it" })
        return base + "api/media/$id/full" + if (query.isEmpty()) "" else query.joinToString("&", prefix = "?")
    }

    fun stream(baseUrl: String, id: String): String =
        (if (baseUrl.endsWith("/")) baseUrl else "$baseUrl/") + "api/media/$id/stream.mp4"

    /**
     * Playback URL: the server redirects to the original when the phone can
     * decode it and the bitrate suits Wi-Fi, else to the 1080p transcode.
     * Every Android device since 2017 decodes HEVC in hardware.
     */
    fun play(baseUrl: String, id: String, codecs: String = "h264,hevc"): String =
        (if (baseUrl.endsWith("/")) baseUrl else "$baseUrl/") + "api/media/$id/play?codecs=$codecs"

    fun clusterThumb(baseUrl: String, id: Int): String =
        (if (baseUrl.endsWith("/")) baseUrl else "$baseUrl/") + "api/clusters/$id/thumb"

    fun shareLink(baseUrl: String, token: String): String =
        (if (baseUrl.endsWith("/")) baseUrl else "$baseUrl/") + "s/$token"
}
