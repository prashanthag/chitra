package com.buildapp.photos.api

import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/** The server address as a user types it, made into one Retrofit accepts. */
object ServerUrl {
    /**
     * "192.168.1.5:8000", " http://nas:8000/ " -> "http://192.168.1.5:8000",
     * "http://nas:8000". Null when it cannot be an http(s) server address.
     * A stored address without a scheme used to crash the app on every start.
     */
    fun normalize(raw: String?): String? {
        val t = raw?.trim().orEmpty()
        if (t.isEmpty()) return null
        val withScheme = if (t.contains("://")) t else "http://$t"
        if (withScheme.toHttpUrlOrNull() == null) return null
        return withScheme.trimEnd('/')
    }
}
