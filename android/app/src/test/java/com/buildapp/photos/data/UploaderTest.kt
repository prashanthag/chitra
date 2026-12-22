package com.buildapp.photos.data

import android.net.Uri
import androidx.test.core.app.ApplicationProvider
import com.buildapp.photos.api.Auth
import com.buildapp.photos.contract.Fixtures
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import java.io.ByteArrayInputStream

/** The backup uploader against a scripted server (Robolectric content URIs). */
@RunWith(RobolectricTestRunner::class)
class UploaderTest {
    private val ctx = ApplicationProvider.getApplicationContext<android.content.Context>()
    private val server = MockWebServer().apply { start() }
    private val url = server.url("/").toString()
    private val bytes = ByteArray(20_000) { (it % 251).toByte() }
    private val uri = Uri.parse("content://media/external/images/media/42")

    /** A content stream can be read once; each upload gets a fresh one. */
    private fun fresh(): Uri {
        shadowOf(ctx.contentResolver).registerInputStream(uri, ByteArrayInputStream(bytes))
        return uri
    }

    @After
    fun tearDown() {
        Auth.token = null; Auth.origin = null
        server.shutdown()
    }

    // REQ-HASH-003 REQ-AND-032: the pre-flight sends names, real sizes and
    // hashes, and reads the server's answer in order.
    @Test
    fun checkSendsTheFilesAndReadsExistsInOrder() {
        server.enqueue(MockResponse().setBody(Fixtures.text("upload_check")))
        val res = Uploader.check(url, listOf(Uploader.CheckFile("new.jpg", 1, "abc"), Uploader.CheckFile("IMG_0001.jpg", 2)))
        assertEquals(listOf(false, true), res.getOrThrow())
        val req = server.takeRequest()
        assertEquals("/api/upload/check", req.path)
        val files = Json.parseToJsonElement(req.body.readUtf8()).jsonObject["files"]!!.jsonArray
        assertEquals("abc", files[0].jsonObject["hash"]!!.jsonPrimitive.content)
        assertFalse(files[1].jsonObject.containsKey("hash"))       // explicitNulls = false
        assertTrue(Uploader.check(url, emptyList()).getOrThrow().isEmpty())
    }

    // REQ-UPLOAD-001 REQ-UPLOAD-005 REQ-AND-020 REQ-AND-031
    @Test
    fun uploadSendsFileFolderDeviceAndToken() {
        Auth.token = "tok"; Auth.origin = url            // signed in to this server
        server.enqueue(MockResponse().setBody("""{"ok":true,"count":1,"items":[{"id":"abc","name":"IMG_1.jpg","indexed":true,"kind":"photo"}]}"""))
        val r = Uploader.uploadOne(ctx, url, fresh(), "IMG_1.jpg", bytes.size.toLong(), "image/jpeg",
            folder = "Camera", device = "Pixel 8", deviceMake = "Google")
        assertTrue(r.ok); assertEquals("abc", r.serverId); assertFalse(r.duplicate)
        val req = server.takeRequest()
        assertEquals("Bearer tok", req.getHeader("Authorization"))
        val body = req.body.readUtf8()
        for (part in listOf("name=\"device\"", "Pixel 8", "name=\"device_make\"", "Google", "name=\"folder\"", "Camera",
                "name=\"file\"; filename=\"IMG_1.jpg\"")) {
            assertTrue(part, body.contains(part))
        }
    }

    // REQ-UPLOAD-004 REQ-AND-032
    @Test
    fun duplicateIsASuccess() {
        server.enqueue(MockResponse().setBody(Fixtures.text("upload")))
        val r = Uploader.uploadOne(ctx, url, fresh(), "new.jpg", bytes.size.toLong(), "image/jpeg")
        assertTrue(r.ok)
    }

    // REQ-UPLOAD-003 REQ-AND-035: a refusal is reported with the server's reason.
    @Test
    fun refusalAndErrorsAreFailuresWithAReason() {
        server.enqueue(MockResponse().setBody("""{"ok":true,"count":1,"items":[{"name":"x.dng","indexed":false,"reason":"unsupported_ext"}]}"""))
        val refused = Uploader.uploadOne(ctx, url, fresh(), "x.dng", bytes.size.toLong(), null)
        assertFalse(refused.ok); assertEquals("unsupported_ext", refused.error)
        assertTrue(refused.permanent)                          // REQ-AND-035: never re-sent
        server.enqueue(MockResponse().setResponseCode(413))
        val tooBig = Uploader.uploadOne(ctx, url, fresh(), "big.jpg", bytes.size.toLong(), null)
        assertEquals("HTTP 413", tooBig.error); assertTrue(tooBig.permanent)
        server.enqueue(MockResponse().setResponseCode(503))
        assertFalse(Uploader.uploadOne(ctx, url, fresh(), "later.jpg", bytes.size.toLong(), null).permanent)
        server.enqueue(MockResponse().setBody("""{"ok":true,"count":0,"items":[]}"""))
        assertEquals("empty response", Uploader.uploadOne(ctx, url, fresh(), "e.jpg", bytes.size.toLong(), null).error)
    }
}
