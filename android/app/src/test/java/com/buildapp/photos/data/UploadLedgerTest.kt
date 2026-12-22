package com.buildapp.photos.data

import androidx.test.core.app.ApplicationProvider
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** The backup ledger on a real SQLite database (Robolectric). */
@RunWith(RobolectricTestRunner::class)
class UploadLedgerTest {
    private val ctx = ApplicationProvider.getApplicationContext<android.content.Context>()

    private fun item(id: Long) = DeviceItem(id, "content://media/$id", "IMG_$id.jpg", 1000L + id, 1L, "Camera", false, 1_700_000_000L + id)

    // REQ-AND-032: what was sent is remembered per server, so switching
    // servers backfills and clearing one server leaves the other alone.
    @Test
    fun ledgerIsPerServerAndSurvivesReopening() {
        val ledger = UploadLedger(ctx)
        ledger.markUploaded("http://a:8000", item(1), "id1", duplicate = false)
        ledger.markUploaded("http://a:8000", item(2), null, duplicate = true)
        ledger.markUploaded("http://b:8000", item(1), "id1b", duplicate = false)
        ledger.markUploaded("http://a:8000", item(1), "id1", duplicate = false)   // re-marking is idempotent
        ledger.close()

        val again = UploadLedger(ctx)
        assertEquals(setOf(1L, 2L), again.uploadedIds("http://a:8000"))
        assertEquals(setOf(1L), again.uploadedIds("http://b:8000"))
        assertEquals(2, again.count("http://a:8000"))
        again.clear("http://a:8000")
        assertEquals(emptySet<Long>(), again.uploadedIds("http://a:8000"))
        assertEquals(1, again.count("http://b:8000"))
    }
}
