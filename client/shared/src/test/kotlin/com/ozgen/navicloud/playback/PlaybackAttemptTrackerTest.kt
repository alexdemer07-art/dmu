package com.ozgen.navicloud.playback

import kotlin.test.Test
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class PlaybackAttemptTrackerTest {
    @Test
    fun `replacement after proxy retry continues the same start measurement`() {
        val tracker = PlaybackAttemptTracker()
        assertTrue(tracker.onCurrentItem("u1", playWhenReady = true))
        assertFalse(tracker.onCurrentItem("u1", playWhenReady = true))

        tracker.markRetryReplacement()
        assertFalse(tracker.onCurrentItem("u2", playWhenReady = true))
        assertFalse(tracker.onCurrentItem("u2", playWhenReady = true))

        // Следующий трек — уже новый замер.
        assertTrue(tracker.onCurrentItem("u3", playWhenReady = true))
    }

    @Test
    fun `paused transition waits for play and reset clears the attempt`() {
        val tracker = PlaybackAttemptTracker()
        assertFalse(tracker.onCurrentItem("u1", playWhenReady = false))
        assertTrue(tracker.onCurrentItem("u1", playWhenReady = true))

        tracker.reset()
        assertTrue(tracker.onCurrentItem("u1", playWhenReady = true))
        tracker.markRetryReplacement()
        tracker.reset()
        assertTrue(tracker.onCurrentItem("u1", playWhenReady = true))
    }

    @Test
    fun `removed media item clears the measured uid`() {
        val tracker = PlaybackAttemptTracker()
        assertTrue(tracker.onCurrentItem("u1", playWhenReady = true))
        assertFalse(tracker.onCurrentItem(null, playWhenReady = true))
        assertTrue(tracker.onCurrentItem("u1", playWhenReady = true))
    }
}
