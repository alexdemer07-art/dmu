package com.ozgen.navicloud.desktop

import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.playback.PlaybackMedia
import com.ozgen.navicloud.playback.PlaybackQueue
import com.ozgen.navicloud.playback.QueueCore
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals

/**
 * Непрерывность потока: если трек не открылся или завис на 0:00,
 * плеер обязан перейти к следующему, а не оставлять волну стоять.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class PlaybackContinuityTest {

    @Test
    fun `wave priming stays paused until play and reuses the loaded stream`() = runTest {
        val engine = FakeEngine()
        val controller = controller(engine)
        controller.primeWave("a")
        runCurrent()
        assertEquals(true, engine.isPaused)
        assertEquals(null, controller.state.value.currentTrack)
        controller.play(listOf(song("a")), context = PlaybackContext.Wave())
        runCurrent()
        assertEquals(false, engine.isPaused)
        assertEquals(0, engine.playCalls)
        assertEquals("${url("a")}?prefetch=1", engine.playingUrl)
    }

    @Test
    fun `stalled track is skipped and next one starts`() = runTest {
        val engine = FakeEngine(stalled = setOf(url("bad")))
        val controller = controller(engine)

        controller.play(
            songs = listOf(song("bad"), song("good")),
            startIndex = 0,
            context = PlaybackContext.Wave("ar1"),
            contextLabel = "wave",
        )
        runCurrent()
        assertEquals("bad", controller.state.value.currentTrack?.song?.id)

        // Direct timeout 2s + proxy retry timeout 2s.
        advanceTimeBy(4_500)
        runCurrent()

        assertEquals("good", controller.state.value.currentTrack?.song?.id)
        assertEquals(url("good"), engine.playingUrl)
    }

    @Test
    fun `DJ hands off the same playing deck only at natural EOF and supports another transition`() = runTest {
        val first = FakeEngine()
        val second = FakeEngine()
        val player = controller(first, second = second)
        player.play(listOf(song("a"), song("b"), song("c")), context = PlaybackContext.Wave())
        advanceTimeBy(3500)
        first.seconds = 166.0
        advanceTimeBy(200)
        assertEquals(url("b"), second.playingUrl)
        assertEquals(true, second.isPaused)
        assertEquals(0.0, second.gain)
        first.seconds = 172.0
        advanceTimeBy(200)
        first.seconds = 176.0
        second.seconds = 4.0
        advanceTimeBy(200)
        assertEquals(first.gain, second.gain, 1e-5)
        assertEquals("a", player.state.value.currentTrack?.song?.id)
        player.togglePlayPause()
        runCurrent()
        assertEquals(true, second.isPaused)
        player.togglePlayPause()
        advanceTimeBy(200)
        assertEquals(false, second.isPaused)
        second.seconds = 8.0
        first.command("stop")
        advanceTimeBy(150)
        assertEquals("b", player.state.value.currentTrack?.song?.id)
        assertEquals(8000L, player.positionMs)
        assertEquals(1.0, second.gain)
        assertEquals(1, second.playCalls)
        advanceTimeBy(3500)
        second.seconds = 172.0
        advanceTimeBy(200)
        second.seconds = 178.0
        advanceTimeBy(200)
        second.command("stop")
        advanceTimeBy(150)
        assertEquals("c", player.state.value.currentTrack?.song?.id)
        assertEquals(url("c"), first.playingUrl)
        assertEquals(1.0, first.gain)
    }

    @Test
    fun `manual next during DJ overlap discards the intro and plays the requested song normally`() = runTest {
        val main = FakeEngine()
        val other = FakeEngine()
        val player = controller(main, second = other)
        player.play(listOf(song("a"), song("b"), song("c")), context = PlaybackContext.Wave())
        advanceTimeBy(3500)
        main.seconds = 172.0
        advanceTimeBy(150)
        main.seconds = 176.0
        other.seconds = 4.0
        advanceTimeBy(150)
        assertEquals(false, other.isPaused)
        player.skipNext()
        runCurrent()
        assertEquals(true, other.isIdle)
        assertEquals(1.0, main.gain)
        assertEquals(2, main.playCalls)
        assertEquals(url("b"), main.playingUrl)
        assertEquals(1000L, player.positionMs)
        assertEquals(1, player.state.value.currentIndex)
    }

    @Test
    fun `choosing another queue entry never keeps the mixed song alive`() = runTest {
        val main = FakeEngine()
        val other = FakeEngine()
        val player = controller(main, second = other)
        player.play(listOf(song("a"), song("b"), song("c")), context = PlaybackContext.Wave())
        advanceTimeBy(3500)
        main.seconds = 172.0
        advanceTimeBy(200)
        main.seconds = 175.0
        advanceTimeBy(200)
        player.seekToUid(player.state.value.queue.last().uid)
        advanceTimeBy(500)
        assertEquals(true, other.isIdle)
        assertEquals(1.0, main.gain)
        assertEquals(url("c"), main.playingUrl)
        assertEquals(2, player.state.value.currentIndex)
    }

    @Test
    fun `DJ leaves a buffering intro silent and falls back to regular advance`() = runTest {
        val main = FakeEngine()
        val other = FakeEngine().apply { waitingForMix = true }
        val player = controller(main, second = other)
        player.play(listOf(song("a"), song("b")), context = PlaybackContext.Wave())
        advanceTimeBy(3500)
        main.seconds = 172.0
        advanceTimeBy(200)
        main.seconds = 177.0
        advanceTimeBy(200)
        assertEquals(true, other.isIdle)
        assertEquals(1.0, main.gain)
        main.command("stop")
        advanceTimeBy(150)
        assertEquals(url("b"), main.playingUrl)
        assertEquals(2, main.playCalls)
    }

    @Test
    fun `stream url failure is skipped instead of killing the queue`() = runTest {
        val engine = FakeEngine()
        val controller = controller(engine, music = FakeMusic(broken = setOf("bad")))

        controller.play(
            songs = listOf(song("bad"), song("good")),
            startIndex = 0,
            context = PlaybackContext.Wave("ar1"),
            contextLabel = "wave",
        )
        runCurrent()
        runCurrent()

        assertEquals("good", controller.state.value.currentTrack?.song?.id)
        assertEquals(url("good"), engine.playingUrl)
    }

    @Test
    fun `rejected mpv load is skipped`() = runTest {
        val engine = FakeEngine(rejected = setOf(url("bad")))
        val controller = controller(engine)

        controller.play(
            songs = listOf(song("bad"), song("good")),
            startIndex = 0,
            context = PlaybackContext.Wave("ar1"),
            contextLabel = "wave",
        )
        runCurrent()
        runCurrent()

        assertEquals("good", controller.state.value.currentTrack?.song?.id)
        assertEquals(url("good"), engine.playingUrl)
    }

    @Test
    fun `track that drops to idle before starting is skipped`() = runTest {
        val engine = FakeEngine(dropsToIdle = setOf(url("bad")))
        val controller = controller(engine)

        controller.play(
            songs = listOf(song("bad"), song("good")),
            startIndex = 0,
            context = PlaybackContext.Wave("ar1"),
            contextLabel = "wave",
        )
        runCurrent()
        assertEquals("bad", controller.state.value.currentTrack?.song?.id)

        // Direct idle grace 500ms + proxy retry idle grace 500ms.
        advanceTimeBy(1_200)
        runCurrent()

        assertEquals("good", controller.state.value.currentTrack?.song?.id)
        assertEquals(url("good"), engine.playingUrl)
    }

    @Test
    fun `when every track is unplayable attempts stop at queue size`() = runTest {
        val engine = FakeEngine(rejected = setOf(url("bad1"), url("bad2")))
        val controller = controller(engine)

        controller.play(
            songs = listOf(song("bad1"), song("bad2")),
            startIndex = 0,
            context = PlaybackContext.Wave("ar1"),
            contextLabel = "wave",
        )
        runCurrent()
        runCurrent()
        advanceTimeBy(5_000)
        runCurrent()

        // Каждому битому треку — попытка direct + одна попытка proxy.
        assertEquals(4, engine.playCalls)
        assertEquals("bad2", controller.state.value.currentTrack?.song?.id)
    }

    @Test
    fun `direct CDN failure retries the same track through proxy`() = runTest {
        var proxyFallback = false
        val engine = FakeEngine(rejected = setOf(url("bad")), rejectProxyToo = false)
        val controller = controller(engine, proxyFallback = { proxyFallback }, markProxy = { proxyFallback = true })

        controller.play(
            songs = listOf(song("bad"), song("good")),
            startIndex = 0,
            context = PlaybackContext.Wave("ar1"),
            contextLabel = "wave",
        )
        runCurrent()
        runCurrent()

        assertEquals("bad", controller.state.value.currentTrack?.song?.id)
        assertEquals("${url("bad")}?proxy=1", engine.playingUrl)
        assertEquals(true, proxyFallback)
    }

    @Test
    fun `chosen occurrence starts before artwork is ready`() = runTest {
        val engine = FakeEngine()
        val controller = controller(engine, FakeMusic(slowArt = true))
        val repeated = song("a").copy(coverArt = "cover")
        controller.play(listOf(repeated, song("b"), repeated), 2)
        runCurrent()
        assertEquals(url("a"), engine.playingUrl)
        assertEquals(2, controller.state.value.currentIndex)
        assertEquals(null, controller.state.value.currentTrack?.artworkUrl)
        advanceTimeBy(1100)
        runCurrent()
        assertEquals("cover", controller.state.value.currentTrack?.artworkUrl)
        assertEquals(1, engine.playCalls)
    }

    @Test
    fun `cache stall resumes via proxy at last position`() = runTest {
        val engine = FakeEngine()
        val controller = controller(engine)
        controller.play(listOf(song("a")))
        advanceTimeBy(500)
        engine.isBuffering = true
        advanceTimeBy(1000)
        assertEquals(true, controller.state.value.isBuffering)
        advanceTimeBy(7500)
        runCurrent()
        assertEquals("${url("a")}?proxy=1", engine.playingUrl)
        assertEquals(1.0, engine.lastSeek)
        assertEquals(2, engine.playCalls)
    }

    private fun kotlinx.coroutines.test.TestScope.controller(
        engine: FakeEngine,
        music: FakeMusic = FakeMusic(),
        proxyFallback: () -> Boolean = { false },
        markProxy: () -> Unit = {},
        second: FakeEngine? = null,
    ) = MpvPlayerController(
        engine = engine,
        musicRepository = music,
        queueCore = FakeQueue(),
        nowMs = { testScheduler.currentTime },
        pollIntervalMs = 50,
        startupTimeoutMs = 2_000,
        idleGraceMs = 500,
        proxyFallbackEnabled = proxyFallback,
        markProxyFallback = markProxy,
        coroutineScope = backgroundScope,
        waveDj = kotlinx.coroutines.flow.MutableStateFlow(second != null),
        secondDeck = second?.let { { it } },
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

private class FakeEngine(
    private val stalled: Set<String> = emptySet(),
    private val rejected: Set<String> = emptySet(),
    private val dropsToIdle: Set<String> = emptySet(),
    private val rejectProxyToo: Boolean = true,
) : AudioEngine {
    var playingUrl: String? = null
    override var isBuffering = false
    var lastSeek = 0.0
    var playCalls: Int = 0
    private var active = false
    private var started = false
    private var paused = false

    override var volume: Int = 100
    override val isPaused: Boolean get() = paused
    override val isIdle: Boolean get() = !active
    var seconds = 1.0
    var waitingForMix = false
    override val readyForMix get() = !isIdle && !waitingForMix
    var gain = 1.0
    override fun setMixGain(gain: Double) { this.gain = gain }
    override val positionSec: Double get() = if (started) seconds else 0.0
    override val durationSec: Double get() = if (started) 180.0 else 0.0

    override fun command(vararg args: String): Int {
        if (args.firstOrNull() == "loadfile") {
            playingUrl = args[1]
            active = true
            started = true
        }
        if (args.firstOrNull() == "stop") {
            active = false
            started = false
        }
        return 0
    }

    override fun preparePaused(url: String): Boolean =
        play(url).also { paused = true }

    override fun play(url: String): Boolean {
        seconds = 1.0
        playingUrl = url
        playCalls++
        paused = false
        val proxied = url.contains("?proxy=1")
        val base = url.substringBefore("?proxy=1")
        val matchUrl = if (rejectProxyToo || !proxied) base else url
        if (matchUrl in rejected) return false
        if (matchUrl in dropsToIdle) {
            // mpv принял loadfile, но сразу вернулся в idle: источник не открылся.
            active = false
            started = false
            return true
        }
        active = true
        started = matchUrl !in stalled
        return true
    }

    override fun setMediaTitle(title: String) = Unit
    override fun setPaused(paused: Boolean) { this.paused = paused }
    override fun seekTo(seconds: Double) { lastSeek = seconds }
}

private class FakeMusic(
    private val slowArt: Boolean = false,
    private val broken: Set<String> = emptySet(),
) : PlaybackMedia {
    override suspend fun streamUrl(songId: String, maxKbps: Int?, format: String?): String {
        if (songId in broken) error("source unavailable")
        return url(songId)
    }

    override suspend fun coverArtUrl(coverArtId: String?, size: Int?): String? {
        if (slowArt) kotlinx.coroutines.delay(500)
        return coverArtId
    }
    override suspend fun scrobble(songId: String, submission: Boolean) = Unit
    override suspend fun reportListen(trackId: String?, seconds: Int, completed: Boolean, qualified: Boolean) = Unit
}

private class FakeQueue : PlaybackQueue {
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
