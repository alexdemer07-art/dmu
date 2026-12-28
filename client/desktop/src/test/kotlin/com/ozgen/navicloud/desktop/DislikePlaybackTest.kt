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
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals

/** Дизлайк убирает трек из очереди, а не только листает дальше. */
@OptIn(ExperimentalCoroutinesApi::class)
class DislikePlaybackTest {

    @Test
    fun `disliking current removes all copies and starts exactly the next track`() = runTest {
        val engine = DislikeFakeEngine()
        val controller = controller(engine)

        controller.play(
            songs = listOf(song("a"), song("b"), song("a"), song("c")),
            startIndex = 0,
            context = PlaybackContext.Wave("ar1"),
            contextLabel = "wave",
        )
        runCurrent()
        assertEquals("a", controller.state.value.currentTrack?.song?.id)

        controller.excludeSong("a")
        runCurrent()

        assertEquals(listOf("b", "c"), controller.state.value.queue.map { it.song.id })
        assertEquals("b", controller.state.value.currentTrack?.song?.id)
        assertEquals(url("b"), engine.playingUrl)
        assertEquals(2, engine.playCalls)
    }

    @Test
    fun `disliking a queued track removes it without touching playback`() = runTest {
        val engine = DislikeFakeEngine()
        val controller = controller(engine)

        controller.play(
            songs = listOf(song("a"), song("b"), song("c")),
            startIndex = 0,
            context = PlaybackContext.Wave("ar1"),
            contextLabel = "wave",
        )
        runCurrent()
        assertEquals("a", controller.state.value.currentTrack?.song?.id)
        val callsBefore = engine.playCalls

        controller.excludeSong("b")
        runCurrent()

        assertEquals(listOf("a", "c"), controller.state.value.queue.map { it.song.id })
        assertEquals("a", controller.state.value.currentTrack?.song?.id)
        assertEquals(url("a"), engine.playingUrl)
        assertEquals(callsBefore, engine.playCalls)
    }

    @Test
    fun `wave prefetch filters locally disliked tracks before buffering`() = runTest {
        val engine = DislikeFakeEngine()
        val music = DislikeFakeMusic(disliked = setOf("d"))
        val queue = DislikeFakeQueue(continuation = listOf(song("d"), song("e")))
        val controller = controller(engine, music, queue)

        controller.play(
            songs = listOf(song("a"), song("b"), song("c")),
            startIndex = 0,
            context = PlaybackContext.Wave(),
            contextLabel = "wave",
        )
        runCurrent()
        runCurrent()

        assertEquals(listOf("a", "b", "c", "e"), controller.state.value.queue.map { it.song.id })
    }

    @Test
    fun `disliking a buffered track purges it before append`() = runTest {
        val engine = DislikeFakeEngine()
        val queue = DislikeFakeQueue(continuation = listOf(song("x"), song("y")))
        val controller = controller(engine, queueCore = queue)

        controller.play(
            songs = (1..10).map { song("q$it") },
            startIndex = 0,
            context = PlaybackContext.Wave(),
            contextLabel = "wave",
        )
        runCurrent()
        runCurrent()

        controller.excludeSong("x")
        runCurrent()
        controller.seekToQueueItem(8)
        runCurrent()
        advanceTimeBy(100)
        runCurrent()

        val ids = controller.state.value.queue.map { it.song.id }
        assertEquals("y", ids.last())
        assertEquals(false, "x" in ids)
    }

    private fun TestScope.controller(
        engine: AudioEngine,
        music: PlaybackMedia = DislikeFakeMusic(),
        queueCore: PlaybackQueue = DislikeFakeQueue(),
    ) = MpvPlayerController(
        engine = engine,
        musicRepository = music,
        queueCore = queueCore,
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

private fun url(id: String) = "https://example.test/stream/$id"

private fun song(id: String) = Song(
    id = id,
    title = id,
    album = null,
    albumId = null,
    artist = null,
    artistId = null,
    coverArt = null,
    duration = 180,
    track = null,
    discNumber = null,
    year = null,
    bitRate = null,
    suffix = null,
    contentType = null,
    size = null,
    starred = false,
)

private class DislikeFakeEngine : AudioEngine {
    var playingUrl: String? = null
    var playCalls: Int = 0
    private var active = false
    private var paused = false

    override var volume: Int = 100
    override val isPaused: Boolean get() = paused
    override val isIdle: Boolean get() = !active
    override val positionSec: Double get() = if (active) 1.0 else 0.0
    override val durationSec: Double get() = if (active) 180.0 else 0.0

    override fun command(vararg args: String): Int {
        if (args.firstOrNull() == "stop") {
            active = false
        }
        return 0
    }

    override fun play(url: String): Boolean {
        playingUrl = url
        playCalls++
        paused = false
        active = true
        return true
    }

    override fun setMediaTitle(title: String) = Unit
    override fun setPaused(paused: Boolean) { this.paused = paused }
    override fun seekTo(seconds: Double) = Unit
}

private class DislikeFakeMusic(
    private val disliked: Set<String> = emptySet(),
) : PlaybackMedia {
    override suspend fun streamUrl(songId: String, maxKbps: Int?, format: String?): String = url(songId)
    override suspend fun coverArtUrl(coverArtId: String?, size: Int?): String? = null
    override suspend fun scrobble(songId: String, submission: Boolean) = Unit
    override suspend fun reportListen(trackId: String?, seconds: Int, completed: Boolean, qualified: Boolean) = Unit
    override suspend fun dislikedIds(): Set<String> = disliked
}

private class DislikeFakeQueue(
    private val continuation: List<Song> = emptyList(),
) : PlaybackQueue {
    override suspend fun isOffline(): Boolean = false
    override suspend fun warm(ids: List<String>) = Unit
    override suspend fun filterForOffline(songs: List<Song>): List<Song> = songs
    override suspend fun fetchContinuation(
        context: PlaybackContext?,
        chunk: Int,
        excludeIds: Collection<String>,
    ): List<Song> = continuation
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
