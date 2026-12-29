package com.ozgen.navicloud.playback

/** Локальная диагностика. Задержка до сигнала плеера, без URL и идентификаторов. */
class PlaybackMetrics(
    private val platform: String,
    private val clock: () -> Long = ::monotonicMs,
    private val log: (String) -> Unit = ::println,
) {
    companion object {
        fun monotonicMs() = System.nanoTime() / 1_000_000L
    }

    private class Stats {
        val starts = ArrayDeque<Long>()
        var stalls = 0
        var stalledMs = 0L
        var retries = 0
        var failures = 0
    }

    private val modes = mutableMapOf<String, Stats>()
    private var mode = ""
    private var pending: Long? = null
    private var stall: Long? = null
    private var started = false

    fun begin(context: PlaybackContext?, at: Long = clock()) {
        end()
        mode = when (context) {
            is PlaybackContext.Podcast -> return
            is PlaybackContext.Wave -> "wave"
            else -> "track"
        }
        modes.getOrPut(mode) { Stats() }
        pending = at
    }

    fun sample(playing: Boolean, buffering: Boolean, paused: Boolean) {
        val stats = modes[mode] ?: return
        val now = clock()
        if (paused) {
            pending = null
            finishStall(now)
        } else if (playing) {
            pending?.let {
                val elapsed = (now - it).coerceAtLeast(0)
                if (stats.starts.size >= 100) stats.starts.removeFirst()
                stats.starts.addLast(elapsed)
                val values = stats.starts.sorted()
                report("start", "ms=$elapsed n=${values.size} p50_ms=${values[(values.size-1)/2]} " +
                    "p95_ms=${values[(values.size * 95 - 1) / 100]}")
            }
            pending = null
            started = true
            finishStall(now)
        } else if (started && buffering && stall == null) {
            stall = now
        }
    }

    fun seek() {
        finishStall(clock())
        started = false
    }

    fun retry() {
        val stats = modes[mode] ?: return
        stats.retries++
        report("proxy_retry", "count=${stats.retries}")
    }

    fun end(failed: Boolean = false) {
        finishStall(clock())
        if (failed) modes[mode]?.let {
            it.failures++
            report("error", "count=${it.failures}")
        }
        started = false
        pending = null
        mode = ""
    }

    private fun finishStall(now: Long) {
        val since = stall ?: return
        stall = null
        val stats = modes[mode] ?: return
        val elapsed = (now - since).coerceAtLeast(0)
        stats.stalls++
        stats.stalledMs += elapsed
        report("rebuffer", "ms=$elapsed count=${stats.stalls} total_ms=${stats.stalledMs}")
    }

    private fun report(event: String, fields: String) {
        log("DMU_PLAYBACK platform=$platform mode=$mode event=$event $fields")
    }
}
