package com.ozgen.navicloud.desktop

import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.StreamQuality
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.playback.PlaybackMedia
import com.ozgen.navicloud.playback.PlaybackQueue
import com.ozgen.navicloud.playback.QueueCore
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

@OptIn(ExperimentalCoroutinesApi::class)
class ShufflePlaybackTest {

    @Test
    fun `shuffle plays every queued track once before any repeat`() = runTest {
        val engine = ShuffleFakeEngine()
        val controller = shuffleController(engine)
        val songs = (1..6).map { song("s$it") }
        controller.play(
            songs = songs,
            startIndex = 0,
            context = PlaybackContext.Wave("ar1"),
            contextLabel = "wave",
        )
        runCurrent()
        controller.toggleShuffle()
        runCurrent()

        val seen = mutableListOf(controller.state.value.currentTrack!!.song.id)
        repeat(songs.size - 1) {
            controller.skipNext()
            runCurrent()
            seen += controller.state.value.currentTrack!!.song.id
        }

        assertEquals(songs.map { it.id }.toSet(), seen.toSet())
        assertEquals(songs.size, seen.distinct().size)
    }

    @Test
    fun `shuffle does not return disliked track after it is excluded`() = runTest {
        val engine = ShuffleFakeEngine()
        val controller = shuffleController(engine)
        val songs = (1..4).map { song("s$it") }
        controller.play(songs, startIndex = 0, context = PlaybackContext.Wave("ar1"), contextLabel = "wave")
        runCurrent()
        controller.toggleShuffle()
        runCurrent()

        val disliked = controller.state.value.currentTrack!!.song.id
        controller.excludeSong(disliked)
        runCurrent()

        val seen = mutableListOf<String>()
        repeat(8) {
            seen += controller.state.value.currentTrack!!.song.id
            controller.skipNext()
            runCurrent()
        }
        assertTrue(disliked !in seen, "дизлайкнутый трек не должен вернуться в круге")
        assertTrue(disliked !in controller.state.value.queue.map { it.song.id })
    }

    private fun TestScope.shuffleController(engine: ShuffleFakeEngine) = MpvPlayerController(
        engine = engine,
        musicRepository = ShuffleFakeMusic(),
        queueCore = ShuffleFakeQueue(),
        quality = MutableStateFlow(StreamQuality.RAW),
        nowMs = { testScheduler.currentTime },
        pollIntervalMs = 50,
        startupTimeoutMs = 2_000,
        idleGraceMs = 500,
        proxyFallbackEnabled = { false },
        markProxyFallback = {},
        coroutineScope = backgroundScope,
    )
}

private fun song(id: String) = Song(
    id = id, title = id, album = null, albumId = null, artist = null, artistId = null,
    coverArt = null, duration = 180, track = null, discNumber = null, year = null,
    bitRate = null, suffix = null, contentType = null, size = null, starred = false,
)

private class ShuffleFakeEngine : AudioEngine {
    private var active = false
    private var paused = false
    override var volume: Int = 100
    override val isPaused: Boolean get() = paused
    override val isIdle: Boolean get() = !active
    override val positionSec: Double get() = if (active) 1.0 else 0.0
    override val durationSec: Double get() = if (active) 180.0 else 0.0
    override fun command(vararg args: String): Int {
        if (args.firstOrNull() == "stop") active = false
        return 0
    }
    override fun play(url: String): Boolean { active = true; paused = false; return true }
    override fun setMediaTitle(title: String) = Unit
    override fun setPaused(paused: Boolean) { this.paused = paused }
    override fun seekTo(seconds: Double) = Unit
}

private class ShuffleFakeMusic : PlaybackMedia {
    override suspend fun streamUrl(songId: String, maxKbps: Int?, format: String?): String =
        "https://example.test/stream/$songId"
    override suspend fun coverArtUrl(coverArtId: String?, size: Int?): String? = null
    override suspend fun scrobble(songId: String, submission: Boolean) = Unit
    override suspend fun reportListen(trackId: String?, seconds: Int, completed: Boolean, qualified: Boolean) = Unit
}

private class ShuffleFakeQueue : PlaybackQueue {
    override suspend fun isOffline(): Boolean = false
    override suspend fun warm(ids: List<String>) = Unit
    override suspend fun filterForOffline(songs: List<Song>): List<Song> = songs
    override suspend fun fetchContinuation(
        context: PlaybackContext?,
        chunk: Int,
        excludeIds: Collection<String>,
    ): List<Song> = emptyList()
    override suspend fun persist(
        songs: List<Song>,
        index: Int,
        positionMs: Long,
        contextLabel: String?,
        context: PlaybackContext?,
        endless: Boolean,
        shuffle: Boolean,
    ) = Unit
    override suspend fun restore(): QueueCore.RestoredQueue? = null
    override suspend fun clearPersisted() = Unit
}
