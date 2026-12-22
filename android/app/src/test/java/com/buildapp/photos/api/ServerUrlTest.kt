package com.buildapp.photos.api

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ServerUrlTest {
    // REQ-AND-030: the forms people type for a LAN server all work.
    @Test
    fun normalisesWhatPeopleType() {
        assertEquals("http://192.168.1.5:8000", ServerUrl.normalize("192.168.1.5:8000"))
        assertEquals("http://192.168.1.5:8000", ServerUrl.normalize("  http://192.168.1.5:8000/ "))
        assertEquals("http://nas:8000", ServerUrl.normalize("nas:8000"))
        assertEquals("https://photos.example.org", ServerUrl.normalize("https://photos.example.org/"))
        // what comes out is always something Retrofit accepts
        for (raw in listOf("192.168.1.5:8000", "nas:8000", "http://h:1/")) PhotoApi.create(ServerUrl.normalize(raw)!!)
    }

    // REQ-AND-030: what cannot be a server is refused, never stored.
    @Test
    fun refusesWhatCannotBeAServer() {
        for (bad in listOf(null, "", "   ", "ftp://x", "http://", "::::")) assertNull(bad, ServerUrl.normalize(bad))
    }
}
