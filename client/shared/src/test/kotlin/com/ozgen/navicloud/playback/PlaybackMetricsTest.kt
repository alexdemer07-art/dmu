package com.ozgen.navicloud.playback

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class PlaybackMetricsTest {
    @Test
    fun `startup includes retry and rebuffer excludes pauses and seeks`() {
        var time = 0L
        val events = mutableListOf<String>()
        val m = PlaybackMetrics("test", { time }, events::add)
        m.begin(PlaybackContext.Wave())
        m.sample(false, true, false)
        m.retry()
        time = 400
        m.sample(true, false, false)
        m.sample(false, true, false)
        time += 150
        m.sample(false, false, true)
        time += 900
        m.sample(true, false, false)
        m.seek()
        m.sample(false, true, false)
        time += 50
        m.sample(true, false, false)
        assertEquals(3, events.size)
        assertTrue("proxy_retry" in events[0])
        assertTrue("mode=wave event=start ms=400" in events[1])
        assertTrue("rebuffer ms=150 count=1 total_ms=150" in events[2])
    }

    @Test
    fun `proxy retry replacement reports a single start from the original click`() {
        var time = 0L
        val events = mutableListOf<String>()
        val m = PlaybackMetrics("test", { time }, events::add)
        val tracker = PlaybackAttemptTracker()
        m.begin(PlaybackContext.Wave(), at = 0)
        assertTrue(tracker.onCurrentItem("u1", playWhenReady = true))
        time = 100
        m.retry()
        tracker.markRetryReplacement()
        assertTrue(!tracker.onCurrentItem("u2", playWhenReady = true))
        time = 400
        m.sample(true, false, false)
        assertEquals(listOf("DMU_PLAYBACK platform=test mode=wave event=proxy_retry count=1",
            "DMU_PLAYBACK platform=test mode=wave event=start ms=400 n=1 p50_ms=400 p95_ms=400"),
            events)
    }

    @Test
    fun `percentiles have a bounded window per mode`() {
        var time = 0L
        val events = mutableListOf<String>()
        val m = PlaybackMetrics("test", { time }, events::add)
        repeat(101) {
            m.begin(null)
            time += it
            m.sample(true, false, false)
        }
        assertTrue("n=100 p50_ms=50 p95_ms=95" in events.last())
        m.begin(PlaybackContext.Wave())
        m.sample(true, false, false)
        assertTrue("n=1 p50_ms=0 p95_ms=0" in events.last())
        m.end(failed = true)
        assertTrue("event=error count=1" in events.last())
    }
}
