package com.ozgen.navicloud.playback

import com.ozgen.navicloud.audio.SleepTimerPreset
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.sin

/** Prepare silently ahead of the overlap. Leave short clips and unknown durations alone. */
const val DJ_PREPARE_MS = 16_000L
const val DJ_FADE_MS = 8_000L
const val DJ_MIN_FADE_MS = 5_000L
const val DJ_TICK_MS = 40L

fun canMixWave(
    enabled: Boolean,
    context: PlaybackContext?,
    shuffle: Boolean,
    repeatOne: Boolean,
    sleep: SleepTimerPreset?,
): Boolean = enabled && context is PlaybackContext.Wave && !shuffle && !repeatOne &&
    sleep != SleepTimerPreset.EndOfTrack

/** One pair of queue entries. The outgoing media clock freezes the fade during a pause. */
class WaveDjFade {
    private var startRemainingMs = 0L
    var started = false
        private set
    var outgoing = 1.0
        private set
    var incoming = 0.0
        private set

    /** Never lower the first track until the second one is actually playing. */
    fun update(remainingMs: Long, ready: Boolean, playing: Boolean, start: () -> Unit): Boolean {
        if (!started) {
            if (remainingMs < DJ_MIN_FADE_MS) return false
            if (remainingMs > DJ_FADE_MS || !ready) return true
            started = true
            start()
            return true
        }
        if (startRemainingMs == 0L) {
            if (!playing) return remainingMs >= DJ_MIN_FADE_MS
            startRemainingMs = remainingMs.coerceAtLeast(1)
        }
        if (!playing) return false
        val progress = 1.0 - (remainingMs.toDouble() / startRemainingMs).coerceIn(0.0, 1.0)
        outgoing = cos(progress * PI / 2)
        incoming = sin(progress * PI / 2)
        return true
    }
}
