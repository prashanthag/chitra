package com.buildapp.photos.api

import com.buildapp.photos.contract.Fixtures
import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class PhotoApiCreateTest {
    // REQ-AND-030: the forms a user types for a LAN server.
    @Test
    fun acceptsServerUrlsWithAndWithoutTrailingSlash() = runTest {
        MockWebServer().use { server ->
            repeat(2) { server.enqueue(MockResponse().setBody(Fixtures.text("health"))) }
            val base = server.url("/").toString()
            assertTrue(PhotoApi.create(base.trimEnd('/')).health().ok)
            assertTrue(PhotoApi.create(base).health().ok)
            assertEquals("/api/health", server.takeRequest().path)
            assertEquals("/api/health", server.takeRequest().path)
        }
        PhotoApi.create("https://photos.example.org")     // throws if refused
    }

    // REQ-AND-030: what Retrofit refuses. The app must never hand these to
    // create() unchecked (a stored one crashed every launch).
    @Test
    fun rejectsUrlsWithoutAScheme() {
        for (bad in listOf("192.168.1.5:8000", "", "nas:8000", "ftp://x")) {
            assertThrows(bad, IllegalArgumentException::class.java) { PhotoApi.create(bad) }
        }
    }

    // REQ-AND-006
    @Test
    fun urlHelpersBuildServerPaths() {
        assertEquals("http://h:1/api/media/abc/full", Urls.full("http://h:1/", "abc"))
        assertEquals("http://h:1/api/clusters/7/thumb", Urls.clusterThumb("http://h:1", 7))
    }
}
