package com.buildapp.photos.api

import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** The Retrofit client the app builds, against a scripted HTTP server. */
class AuthHeaderTest {
    private val server = MockWebServer().apply { start() }

    @After
    fun tearDown() {
        Auth.token = null; Auth.origin = null
        server.shutdown()
    }

    // REQ-AND-020: every API request carries the session token once signed
    // in, and none is sent while the server is open (signed out).
    @Test
    fun bearerTokenRidesOnApiRequestsOnlyWhenSignedIn() = runTest {
        val health = """{"ok":true,"items_indexed":3,"heic_supported":true,"media_root":"/m"}"""
        server.enqueue(MockResponse().setBody(health))
        server.enqueue(MockResponse().setBody(health))
        val api = PhotoApi.create(server.url("/").toString())

        Auth.token = null
        assertEquals(3, api.health().itemsIndexed)
        assertNull(server.takeRequest().getHeader("Authorization"))

        Auth.token = "tok123"; Auth.origin = server.url("/").toString()
        api.health()
        val r = server.takeRequest()
        assertEquals("Bearer tok123", r.getHeader("Authorization"))
        assertEquals("/api/health", r.path)
    }

    // REQ-AND-025: a token issued by another server never rides along, on
    // any client (Retrofit, Coil, uploads) or on raw connections.
    @Test
    fun tokenIsNotSentToAnotherServer() = runTest {
        server.enqueue(MockResponse().setBody("""{"ok":true,"items_indexed":0,"heic_supported":true,"media_root":"/m"}"""))
        Auth.token = "tok123"; Auth.origin = "http://192.168.1.5:8000"
        PhotoApi.create(server.url("/").toString()).health()
        assertNull(server.takeRequest().getHeader("Authorization"))
        assertEquals(emptyMap<String, String>(), Auth.headers(server.url("/api/media/x/full").toString()))
        assertEquals(mapOf("Authorization" to "Bearer tok123"), Auth.headers("http://192.168.1.5:8000/api/media/x/full"))
        assertEquals(emptyMap<String, String>(), Auth.headers("http://192.168.1.5:8001/api/media/x/full"))
    }
}
