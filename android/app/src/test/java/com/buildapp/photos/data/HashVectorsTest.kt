package com.buildapp.photos.data

import com.buildapp.photos.contract.Fixtures
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Test

class HashVectorsTest {
    // REQ-HASH-001 REQ-AND-033: the phone's hash equals the server's, at every
    // boundary of the head/tail windows (vectors written by the server suite).
    @Test
    fun matchesTheServerAtEveryBoundary() {
        val doc = Json.parseToJsonElement(Fixtures.text("hash_vectors")).jsonObject
        val vectors = doc["vectors"]!!.jsonArray
        assertEquals(15, vectors.size)
        for (v in vectors) {
            val size = v.jsonObject["size"]!!.jsonPrimitive.int
            val bytes = ByteArray(size) { i -> ((i * 31 + (i shr 8) * 7) and 0xFF).toByte() }
            assertEquals("size $size", v.jsonObject["hash"]!!.jsonPrimitive.content, ContentHash.of(bytes))
        }
    }
}
