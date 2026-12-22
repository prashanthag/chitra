package com.buildapp.photos.data

import androidx.datastore.preferences.core.edit
import androidx.test.core.app.ApplicationProvider
import com.buildapp.photos.api.Auth
import com.buildapp.photos.api.PhotoApi
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** The session belongs to the server that issued it (found by exploratory
 *  testing: a second address received the first server's token). */
@RunWith(RobolectricTestRunner::class)
class SessionOriginTest {
    private val ctx = ApplicationProvider.getApplicationContext<android.content.Context>()
    private val settings = SettingsRepository(ctx)
    private val first = MockWebServer().apply { start() }
    private val second = MockWebServer().apply { start() }
    private val health = """{"ok":true,"items_indexed":1,"heic_supported":true,"media_root":"/m"}"""

    @After
    fun tearDown() {
        runBlocking { settings.setSession(null, null) }
        Auth.token = null
        first.shutdown()
        second.shutdown()
    }

    // REQ-AND-025
    @Test
    fun tokenIsNotSentToAnotherServer() = runTest {
        settings.setServerUrl(first.url("/").toString())
        settings.setSession("tok-first", "ana")
        settings.setServerUrl(second.url("/").toString())       // the user types another address
        second.enqueue(MockResponse().setBody(health))
        PhotoApi.create(settings.serverUrl.first()).health()
        assertNull(second.takeRequest().getHeader("Authorization"))
    }

    // REQ-AND-025 REQ-AND-020: the server that issued it still gets it,
    // including after the same address is saved again.
    @Test
    fun tokenStillGoesToItsOwnServer() = runTest {
        settings.setServerUrl(first.url("/").toString())
        settings.setSession("tok-first", "ana")
        settings.setServerUrl(first.url("/").toString().trimEnd('/'))
        first.enqueue(MockResponse().setBody(health))
        PhotoApi.create(settings.serverUrl.first()).health()
        assertEquals("Bearer tok-first", first.takeRequest().getHeader("Authorization"))
    }

    // REQ-AND-025: an older install that never changed the default address has
    // no saved address and no origin; its session must survive the update.
    @Test
    fun anOldSessionOnTheDefaultAddressIsKept() = runTest {
        ctx.settingsDataStore.edit { it.clear(); it[SettingsKeys.SESSION_TOKEN] = "tok-old" }
        assertEquals(SettingsRepository.DEFAULT_SERVER_URL, settings.sessionOrigin.first())
        settings.setServerUrl(SettingsRepository.DEFAULT_SERVER_URL)
        assertEquals("tok-old", settings.sessionToken.first())
    }
}
