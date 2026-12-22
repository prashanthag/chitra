package com.buildapp.photos

import android.content.Context
import android.content.pm.ApplicationInfo
import androidx.test.core.app.ApplicationProvider
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/** What the merged manifest promises the platform. */
@RunWith(RobolectricTestRunner::class)
class ManifestTest {
    private val info = ApplicationProvider.getApplicationContext<Context>().applicationInfo

    // REQ-AND-041: LAN servers speak plain HTTP.
    @Test
    fun cleartextHttpIsAllowedForLanServers() {
        assertTrue(info.flags and ApplicationInfo.FLAG_USES_CLEARTEXT_TRAFFIC != 0)
    }

    // REQ-AND-042
    @Test
    fun runsFromAndroid7AndTargetsApi34() {
        assertEquals(24, info.minSdkVersion)
        assertEquals(34, info.targetSdkVersion)
    }
}
