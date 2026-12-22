package com.buildapp.photos.contract

import com.buildapp.photos.api.Auth
import com.buildapp.photos.api.FolderLockBody
import com.buildapp.photos.api.IdsBody
import com.buildapp.photos.api.LoginBody
import com.buildapp.photos.api.MoveBody
import com.buildapp.photos.api.NewAlbumBody
import com.buildapp.photos.api.NewUserBody
import com.buildapp.photos.api.PasswordBody
import com.buildapp.photos.api.PhotoApi
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Every response the app decodes, as the real server sent it (contracts/),
 * fed through the app's own Retrofit client and models. A model that cannot
 * read what the server sends fails here instead of on a phone.
 */
class ContractDecodingTest {
    private val server = MockWebServer().apply { start() }
    private val api = PhotoApi.create(server.url("/").toString())

    @After
    fun tearDown() {
        Auth.token = null
        server.shutdown()
    }

    private fun serve(name: String, code: Int = 200) {
        server.enqueue(MockResponse().setResponseCode(code).setBody(Fixtures.text(name)))
    }

    private fun request(): RecordedRequest = server.takeRequest()

    // REQ-HEALTH-001 REQ-AND-020
    @Test
    fun health_and_auth_state() = runTest {
        serve("health")
        assertTrue(api.health().itemsIndexed > 0)
        serve("auth_state_open")
        val open = api.authState()
        assertFalse(open.authRequired); assertNull(open.user); assertTrue(open.canDelete)
        serve("auth_state_admin")
        val admin = api.authState()
        assertEquals("admin", admin.user!!.role); assertTrue(admin.canDelete)
        serve("auth_state_member")
        assertFalse(api.authState().canDelete)
        assertEquals("/api/health", request().path)
        repeat(3) { assertEquals("/api/auth/state", request().path) }
    }

    // REQ-AUTH-003 REQ-AUTH-005 REQ-AND-020
    @Test
    fun accounts() = runTest {
        serve("login")
        val login = api.login(LoginBody("ana", "ana-pass"))
        assertTrue(login.token.length >= 32)
        val body = Json.parseToJsonElement(request().body.readUtf8()).jsonObject
        assertEquals("android", body["device"]!!.jsonPrimitive.content)
        serve("users")
        assertTrue(api.users().any { it.role == "admin" })
        serve("create_user")
        api.createUser(NewUserBody("zed", "zed-pass"))
        request()
        // A dropped role once made the server create an admin: it must be sent.
        assertEquals("member", Json.parseToJsonElement(request().body.readUtf8()).jsonObject["role"]!!.jsonPrimitive.content)
        serve("logout")
        assertTrue(api.logout().ok)
    }

    // REQ-LOCK-001 REQ-LOCK-004 REQ-AND-023
    @Test
    fun locked_folder() = runTest {
        serve("locked_unlock")
        assertEquals(JsonPrimitive(true), api.unlockLocked(PasswordBody("pw"))["ok"])
        serve("lock_media")
        assertEquals(1, api.lockMedia(IdsBody(listOf("a"))).locked)
        serve("unlock_media")
        assertEquals(1, api.unlockMedia(IdsBody(listOf("a"))).unlocked)
        serve("folder_lock")
        api.lockFolderAlbum(FolderLockBody("uploads", "Camera"))
        serve("ok")
        assertTrue(api.lockUserAlbum(3).ok)
        serve("media_page_locked")
        val locked = api.media(page = 1, locked = 1)
        assertTrue(locked.items.isNotEmpty() && locked.items.size == locked.total)
        serve("user_albums_sealed")
        val sealed = api.userAlbums().single { it.locked }
        assertTrue(sealed.sealed); assertNull(sealed.cover)
        serve("user_albums_unsealed")
        assertFalse(api.userAlbums().single { it.locked }.sealed)
    }

    // REQ-FEED-007 REQ-AND-001
    @Test
    fun media_pages_and_detail() = runTest {
        for (name in listOf("media_page", "media_page_dated", "media_page_uploads", "media_page_empty")) {
            serve(name)
            val page = api.media(page = 1)
            assertEquals(name, page.items.size.coerceAtMost(page.total), page.items.size)
        }
        serve("media_page")
        val items = api.media(page = 1).items
        assertTrue(items.any { it.takenAt == null })            // undated items decode
        assertTrue(items.any { it.kind == "video" })
        serve("media_detail_photo")
        val photo = api.meta("x")
        assertNotNull(photo.lat); assertEquals("Bengaluru, Karnataka, IN", photo.place)
        assertEquals("f/1.8", photo.exposure!!["aperture"])
        serve("media_detail_video")
        assertTrue(api.meta("x").video!!.containsKey("duration"))
        serve("media_detail_broken_video")
        assertNull(api.meta("x").width)
    }

    // REQ-ALB-001 REQ-UALB-001 REQ-UALB-002 REQ-AND-009
    @Test
    fun albums() = runTest {
        serve("albums")
        val albums = api.albums()
        assertTrue(albums.any { it.album == "Scans" && it.label == "Scans" && it.key == "Scans" })
        serve("user_album_create")
        val created = api.createUserAlbum(NewAlbumBody("Trip", listOf("a")))
        assertEquals("Trip", created.album.name)
        serve("user_album_items_add")
        assertEquals(1, api.addToUserAlbum(created.album.id, IdsBody(listOf("b"))).added)
        serve("user_album_items_remove")
        assertEquals(1, api.removeFromUserAlbum(created.album.id, IdsBody(listOf("b"))).removed)
        assertEquals("/api/albums", request().path)            // the folder albums above
        assertEquals("POST", request().method)                 // create
        assertEquals("/api/user_albums/${created.album.id}/items", request().path)   // add
        val remove = request()
        assertEquals("DELETE", remove.method)
        assertTrue(remove.body.readUtf8().contains("\"ids\""))
        serve("user_album_media")
        assertTrue(api.userAlbumMedia(created.album.id).isNotEmpty())
        serve("user_album_share")
        assertTrue(api.shareUserAlbum(created.album.id).url.startsWith("/s/a/"))
        serve("user_albums_contains")
        assertEquals(true, api.userAlbums("a").first().contains)
    }

    // REQ-TL-001 REQ-MEM-001 REQ-SEARCH-001 REQ-PEOPLE-001 REQ-MAP-001 REQ-AND-001 REQ-AND-005
    @Test
    fun browse_endpoints() = runTest {
        serve("timeline"); assertTrue(api.timeline().isNotEmpty())
        serve("memories"); assertTrue(api.memories().groups.isNotEmpty())
        serve("search_semantic"); assertTrue(api.searchSemantic("sea").items.isNotEmpty())
        serve("clusters"); assertTrue(api.clusters().any { it.name == null })
        serve("cluster_media"); api.clusterMedia(1)
        serve("faces_status"); assertTrue(api.facesStatus().clusters > 0)
        serve("persons"); assertEquals("Ravi", api.persons().single().name)
        serve("locations"); assertTrue(api.locations().isNotEmpty())
    }

    // REQ-FAV-001 REQ-TRASH-001 REQ-ARCH-001 REQ-EDIT-001 REQ-EDIT-003 REQ-SHARE-001 REQ-ORG-002 REQ-AND-006
    @Test
    fun item_actions() = runTest {
        serve("favorite"); assertTrue(api.toggleFavorite("x").favorite)
        serve("trash"); api.trash("x")
        serve("restore"); api.restore("x")
        serve("archive"); api.archive("x")
        serve("rotate"); assertEquals(JsonPrimitive(1), api.rotate("x")["edit_version"])
        serve("edit"); api.edit("x", mapOf("brightness" to JsonPrimitive(1.1)))
        serve("share"); assertTrue(api.share("x").token.isNotEmpty())
        serve("move"); assertEquals("Winter", api.moveMedia(MoveBody(listOf("x"), "Winter")).album)
    }

    // REQ-SCAN-001 REQ-AND-009
    @Test
    fun rescan_response_decodes() = runTest {
        serve("rescan")
        val r = api.rescan()
        assertEquals(JsonPrimitive(true), r["ok"])
        assertNotNull(r["scan"]!!.jsonObject["running"]!!.jsonPrimitive.content.toBooleanStrictOrNull())
    }
}
