package com.ozgen.navicloud.desktop

import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.playback.PlaybackMedia
import com.ozgen.navicloud.playback.PlaybackQueue
import com.ozgen.navicloud.playback.QueueCore
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

@OptIn(ExperimentalCoroutinesApi::class)
class PodcastPlayerTest {

    private fun episodeSong(id: String, resumeMs: Long = 0L) = Song(
        id = id,
        title = id,
        album = "Шоу",
        albumId = "pd_show",
        artist = "Автор",
        artistId = null,
        coverArt = "pd_show",
        duration = 100,
        track = null,
        discNumber = null,
        year = null,
        bitRate = null,
        suffix = null,
        contentType = null,
        size = null,
        starred = false,
        resumePositionMs = resumeMs,
    )

    private fun TestScope.controller(
        engine: PodcastEngine,
        music: PodcastMusic = PodcastMusic(),
        proxyFallback: () -> Boolean = { false },
        markProxy: () -> Unit = {},
    ) = MpvPlayerController(
        engine = engine,
        musicRepository = music,
        queueCore = PodcastQueueCore(),
        nowMs = { testScheduler.currentTime },
        pollIntervalMs = 50,
        startupTimeoutMs = 2_000,
        idleGraceMs = 500,
        proxyFallbackEnabled = proxyFallback,
        markProxyFallback = markProxy,
        coroutineScope = backgroundScope,
    )

    @Test
    fun `podcast retries proxy once without toggling music flag and stops with retry on double failure`() = runTest {
        var musicFlag = false
        val engine = PodcastEngine(rejected = setOf(podcastUrl("pe_1")))
        val music = PodcastMusic()
        val controller = controller(engine, music, proxyFallback = { musicFlag }, markProxy = { musicFlag = true })

        controller.play(
            songs = listOf(episodeSong("pe_1"), episodeSong("pe_2")),
            startIndex = 0,
            context = PlaybackContext.Podcast("pd_show"),
            contextLabel = "Шоу",
        )
        runCurrent()
        runCurrent()
        runCurrent()

        assertEquals(2, engine.playCalls)
        assertTrue(engine.urls.last().contains("proxy=1"))
        assertEquals(false, musicFlag)
        // Не перескочил на второй выпуск, а остановился с ошибкой для «Повторить».
        assertEquals("pe_1", controller.state.value.currentTrack?.song?.id)
        assertNotNull(controller.playbackError.value)

        engine.rejected = emptySet()
        controller.retryFailedPlayback()
        runCurrent()
        runCurrent()
        assertNull(controller.playbackError.value)
        assertEquals(true, controller.state.value.isPlaying)
    }

    @Test
    fun `podcast queue wraps on natural end and speed applies only to podcasts`() = runTest {
        val engine = PodcastEngine()
        val controller = controller(engine)
        controller.play(
            songs = listOf(episodeSong("pe_2"), episodeSong("pe_1")),
            startIndex = 1,
            context = PlaybackContext.Podcast("pd_show"),
            contextLabel = "Шоу",
        )
        runCurrent()
        runCurrent()
        advanceTimeBy(200)
        runCurrent()
        assertEquals("pe_1", controller.state.value.currentTrack?.song?.id)

        controller.setSpeed(1.5f)
        assertEquals(1.5f, controller.playbackSpeed.value)
        assertEquals(1.5f, engine.appliedSpeed)

        // Естественный конец последнего выпуска → заворот к первому.
        engine.finish()
        advanceTimeBy(3_500)
        runCurrent()
        runCurrent()
        assertEquals("pe_2", controller.state.value.currentTrack?.song?.id)

        // Ручной «назад» с первого (позиция 0) → заворот к последнему.
        controller.skipPrevious()
        runCurrent()
        runCurrent()
        assertEquals("pe_1", controller.state.value.currentTrack?.song?.id)
    }

    @Test
    fun `podcast reports progress and restores resume position`() = runTest {
        val engine = PodcastEngine()
        val music = PodcastMusic()
        val controller = controller(engine, music)
        controller.play(
            songs = listOf(episodeSong("pe_1", resumeMs = 40_000L)),
            startIndex = 0,
            context = PlaybackContext.Podcast("pd_show"),
            contextLabel = "Шоу",
        )
        runCurrent()
        runCurrent()
        runCurrent()
        advanceTimeBy(1_000)
        runCurrent()
        assertTrue(music.progress.any { it.first == "pe_1" })
        assertTrue(engine.seeks.contains(40.0))

        // Музыка после подкаста играет на 1×.
        controller.play(
            songs = listOf(Song("tr_1", "Трек", null, null, null, null, null, 180, null, null, null, null, null, null, null, false)),
            startIndex = 0,
            context = null,
            contextLabel = "music",
        )
        runCurrent()
        runCurrent()
        assertEquals(1.0f, engine.appliedSpeed)
    }
}

private fun podcastUrl(id: String) = "https://example.test/api/podcasts/episodes/$id/stream?fallback=1"

private class PodcastEngine(
    var rejected: Set<String> = emptySet(),
) : AudioEngine {
    var playCalls = 0
    var playingUrl: String? = null
    val urls = mutableListOf<String>()
    val seeks = mutableListOf<Double>()
    var appliedSpeed = 1.0f
    private var active = false
    private var paused = false
    override var volume: Int = 100
    override val isPaused: Boolean get() = paused
    override val isIdle: Boolean get() = !active
    override val positionSec: Double get() = if (active) 1.0 else 0.0
    override val durationSec: Double get() = if (active) 100.0 else 0.0

    override fun command(vararg args: String): Int {
        if (args.firstOrNull() == "stop") active = false
        return 0
    }

    override fun play(url: String): Boolean {
        urls += url
        playCalls++
        val base = url.substringBefore("&proxy=1").substringBefore("?proxy=1")
        if (base in rejected) return false
        playingUrl = url
        active = true
        paused = false
        return true
    }

    override fun setMediaTitle(title: String) = Unit
    override fun setPaused(paused: Boolean) { this.paused = paused }
    override fun seekTo(seconds: Double) { seeks += seconds }
    override fun setSpeed(speed: Float) { appliedSpeed = speed }
    fun finish() { active = false }
}

private class PodcastMusic : PlaybackMedia {
    val progress = mutableListOf<Triple<String, Long, Long>>()
    override suspend fun streamUrl(songId: String, maxKbps: Int?, format: String?): String =
        "${
            if (songId.startsWith("pe_")) "https://example.test/api/podcasts/episodes/$songId/stream?fallback=1"
            else "https://example.test/stream/$songId"
        }"

    override suspend fun coverArtUrl(coverArtId: String?, size: Int?): String? = null
    override suspend fun scrobble(songId: String, submission: Boolean) = Unit
    override suspend fun reportListen(trackId: String?, seconds: Int, completed: Boolean, qualified: Boolean) = Unit
    override suspend fun reportPodcastProgress(episodeId: String, positionMs: Long, durationMs: Long) {
        progress += Triple(episodeId, positionMs, durationMs)
    }
}

private class PodcastQueueCore : PlaybackQueue {
    override suspend fun isOffline(): Boolean = false
    override suspend fun warm(ids: List<String>) = Unit
    override suspend fun filterForOffline(songs: List<Song>): List<Song> = songs
    override suspend fun fetchContinuation(context: PlaybackContext?, chunk: Int, excludeIds: Collection<String>) = emptyList<Song>()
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
