package com.ozgen.navicloud.playback

import com.ozgen.navicloud.audio.SleepTimerPreset
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class WaveDjTest {
    @Test
    fun onlySequentialWavePlaybackCanMix() {
        val wave = PlaybackContext.Wave(seedTrackId = "a")
        assertTrue(canMixWave(true, wave, false, false, null))
        assertFalse(canMixWave(false, wave, false, false, null))
        assertFalse(canMixWave(true, PlaybackContext.Favorites, false, false, null))
        assertFalse(canMixWave(true, PlaybackContext.Podcast("show"), false, false, null))
        assertFalse(canMixWave(true, wave, true, false, null))
        assertFalse(canMixWave(true, wave, false, true, null))
        assertFalse(canMixWave(true, wave, false, false, SleepTimerPreset.EndOfTrack))
    }

    @Test
    fun gainsFollowTheMediaClockAndStartOnlyOnce() {
        var starts = 0
        val fade = WaveDjFade()
        fun tick(ms: Long, playing: Boolean = true) = fade.update(ms, true, playing) { starts++ }
        assertTrue(tick(8_100, false))
        assertEquals(0, starts)
        assertTrue(tick(8_000, false))
        assertTrue(tick(7_900, false))
        assertEquals(1.0, fade.outgoing)
        assertEquals(0.0, fade.incoming)
        assertTrue(tick(7_800))
        repeat(2) {
            assertTrue(tick(3_900))
            assertEquals(fade.outgoing, fade.incoming, 1e-6)
            assertEquals(1.0, fade.outgoing * fade.outgoing + fade.incoming * fade.incoming, 1e-6)
        }
        assertTrue(tick(0))
        assertEquals(0.0, fade.outgoing, 1e-6)
        assertEquals(1.0, fade.incoming, 1e-6)
        assertEquals(1, starts)
    }

    @Test
    fun lateOrStalledStreamFallsBackToNormalPlayback() {
        val late = WaveDjFade()
        assertTrue(late.update(7_000, false, false) { error("not ready") })
        assertFalse(late.update(4_999, true, false) { error("too late") })
        val fade = WaveDjFade()
        assertTrue(fade.update(6_000, true, false) {})
        assertTrue(fade.update(5_900, true, true) {})
        assertFalse(fade.update(4_000, false, false) {})
    }
}
