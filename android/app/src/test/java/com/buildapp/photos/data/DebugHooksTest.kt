package com.buildapp.photos.data

import android.content.Intent
import androidx.test.core.app.ApplicationProvider
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assume.assumeFalse
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class DebugHooksTest {
    // REQ-AND-040: outside the E2E build, launch extras from another app
    // change nothing (the launcher activity is exported).
    @Test
    fun launchExtrasAreIgnoredOutsideTheE2eBuild() = runBlocking {
        val ctx = ApplicationProvider.getApplicationContext<android.content.Context>()
        assumeFalse("this is the E2E build", ctx.resources.getBoolean(com.buildapp.photos.R.bool.e2e_hooks))
        val settings = SettingsRepository(ctx)
        val before = settings.serverUrl.first()
        DebugHooks.apply(ctx, Intent().putExtra("server_url", "http://evil.example:9").putExtra("backup_enable", true))
        assertEquals(before, settings.serverUrl.first())
        assertEquals(false, settings.backupEnabled.first())
    }
}
