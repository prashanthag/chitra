package com.buildapp.photos.ui

import android.app.Application
import android.os.Looper
import androidx.test.core.app.ApplicationProvider
import com.buildapp.photos.contract.Fixtures
import com.buildapp.photos.data.SettingsRepository
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** The gallery's state machine against a scripted server. */
@RunWith(RobolectricTestRunner::class)
class GalleryViewModelTest {
    private val app = ApplicationProvider.getApplicationContext<Application>()
    private val server = MockWebServer()
    private val firstPageGate = CountDownLatch(1)
    @Volatile private var mediaCalls = 0

    private fun start() {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path!!
                return when {
                    path.startsWith("/api/media?") -> {
                        if (mediaCalls++ == 0) firstPageGate.await(10, TimeUnit.SECONDS)   // the slow first page
                        MockResponse().setBody(Fixtures.text("media_page"))
                    }
                    path == "/api/health" -> MockResponse().setBody(Fixtures.text("health"))
                    path == "/api/memories" -> MockResponse().setBody(Fixtures.text("memories"))
                    path == "/api/auth/state" -> MockResponse().setBody(Fixtures.text("auth_state_open"))
                    else -> MockResponse().setResponseCode(404)
                }
            }
        }
        server.start()
    }

    @After
    fun tearDown() {
        firstPageGate.countDown()
        server.shutdown()
    }

    private fun await(what: String, cond: () -> Boolean) {
        val deadline = System.currentTimeMillis() + 10_000
        while (System.currentTimeMillis() < deadline) {
            shadowOf(Looper.getMainLooper()).idle()
            if (cond()) return
            Thread.sleep(20)
        }
        throw AssertionError("timed out waiting for $what")
    }

    private fun viewModelFor(url: String): GalleryViewModel {
        runBlocking { SettingsRepository(app).setServerUrl(url) }
        return GalleryViewModel(app)
    }

    // REQ-AND-001 REQ-AND-004
    @Test
    fun loadsTheFirstPage() {
        start()
        firstPageGate.countDown()
        val vm = viewModelFor(server.url("/").toString())
        await("first page") { vm.state.value.items.isNotEmpty() }
        val s = vm.state.value
        assertFalse(s.loading)
        assertEquals(1, s.page)
        val paths = generateSequence { server.takeRequest(200, TimeUnit.MILLISECONDS)?.path }.toList()
        assertTrue(paths.toString(), "/api/media?page=1&per_page=80&dated=1" in paths)
    }

    // REQ-AND-002: switching filter while the first page is still loading
    // must end with the new filter's list, not a spinner that never stops.
    @Test
    fun changingFilterDuringALoadStillLoads() {
        start()
        val vm = viewModelFor(server.url("/").toString())
        await("first request in flight") { mediaCalls == 1 && vm.state.value.loading }
        vm.setFilter(Filter.VIDEOS)
        firstPageGate.countDown()
        await("videos list or give up") { !vm.state.value.loading || mediaCalls >= 2 }
        await("videos list loaded") { vm.state.value.filter == Filter.VIDEOS && vm.state.value.items.isNotEmpty() }
        assertFalse(vm.state.value.loading)
    }

    // REQ-AND-030: a stored "host:port" (no scheme) is accepted as
    // http://host:port; it must not crash the app on every start (an
    // exception in the start-up coroutine surfaces from idle()).
    @Test
    fun startsWithAStoredAddressThatHasNoScheme() {
        start()
        firstPageGate.countDown()
        val hostPort = server.url("/").toString().removePrefix("http://")
        val vm = viewModelFor(hostPort)
        await("first page from host:port") { vm.state.value.items.isNotEmpty() }
        assertEquals("http://" + hostPort.trimEnd('/'), vm.state.value.serverUrl)
    }

    // REQ-AND-003: photos added while the user scrolls shift the pages, so a
    // later page can repeat items already shown; each appears once.
    @Test
    fun overlappingPagesNeverShowAnItemTwice() {
        val template = kotlinx.serialization.json.Json.parseToJsonElement(Fixtures.text("media_page"))
            .jsonObject["items"]!!.jsonArray[0].jsonObject
        fun page(ids: IntRange, total: Int): String {
            val items = ids.map { i ->
                kotlinx.serialization.json.JsonObject(template + ("id" to kotlinx.serialization.json.JsonPrimitive("m$i")))
            }
            return kotlinx.serialization.json.JsonObject(mapOf(
                "items" to kotlinx.serialization.json.JsonArray(items),
                "page" to kotlinx.serialization.json.JsonPrimitive(1),
                "per_page" to kotlinx.serialization.json.JsonPrimitive(80),
                "total" to kotlinx.serialization.json.JsonPrimitive(total))).toString()
        }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path!!
                return when {
                    path.startsWith("/api/media?page=1&") -> MockResponse().setBody(page(0 until 80, 160))
                    path.startsWith("/api/media?page=2&") -> MockResponse().setBody(page(40 until 120, 160))
                    path == "/api/health" -> MockResponse().setBody(Fixtures.text("health"))
                    path == "/api/memories" -> MockResponse().setBody(Fixtures.text("memories"))
                    path == "/api/auth/state" -> MockResponse().setBody(Fixtures.text("auth_state_open"))
                    else -> MockResponse().setResponseCode(404)
                }
            }
        }
        server.start()
        val vm = viewModelFor(server.url("/").toString())
        await("first page") { vm.state.value.items.size == 80 && !vm.state.value.loading }
        vm.loadNext()
        await("second page") { vm.state.value.items.size > 80 && !vm.state.value.loading }
        val ids = vm.state.value.items.map { it.id }
        assertEquals((0 until 120).map { "m$it" }, ids)
    }
}
