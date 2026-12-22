package com.buildapp.photos.api

import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.Interceptor
import okhttp3.Response

/**
 * The session token, held in memory for every HTTP client in the app (API,
 * images, video, uploads) and persisted in Settings. Null while the server
 * is open (no accounts yet) or after signing out.
 */
object Auth {
    @Volatile var token: String? = null

    /** The server address that issued [token]: it is sent there and nowhere
     *  else, so a mistyped or hostile address never receives a session. */
    @Volatile var origin: String? = null

    fun sameOrigin(url: HttpUrl?, base: String?): Boolean {
        val b = base?.toHttpUrlOrNull() ?: return false
        return url != null && url.scheme == b.scheme && url.host == b.host && url.port == b.port
    }

    /** Adds `Authorization: Bearer <token>` to requests for the server that issued it. */
    val interceptor = Interceptor { chain ->
        val t = token
        val req = if (t != null && sameOrigin(chain.request().url, origin))
            chain.request().newBuilder().header("Authorization", "Bearer $t").build()
        else chain.request()
        chain.proceed(req)
    }

    /** The header for a request to [url], when [url] is on the issuing server. */
    fun headers(url: String): Map<String, String> {
        val t = token ?: return emptyMap()
        return if (sameOrigin(url.toHttpUrlOrNull(), origin)) mapOf("Authorization" to "Bearer $t") else emptyMap()
    }
}
