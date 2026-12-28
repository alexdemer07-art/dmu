package com.ozgen.navicloud.playback

import com.ozgen.navicloud.core.model.PodcastEpisode
import com.ozgen.navicloud.core.model.PodcastShow
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.ActiveDownload
import com.ozgen.navicloud.data.DownloadsPort
import com.ozgen.navicloud.data.LikeDownloads
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class PodcastPlaybackTest {

    private fun episode(id: String, durationMs: Long = 100_000L, pos: Long = 0L) = PodcastEpisode(
        id = id,
        showId = "pd_show",
        title = "Выпуск $id",
        durationMs = durationMs,
        positionMs = pos,
        showTitle = "Шоу",
        showAuthor = "Автор",
    )

    @Test
    fun `podcast ids are distinguished from music ids`() {
        assertTrue(isPodcastId("pe_123"))
        assertTrue(isPodcastId("pd_123"))
        assertTrue(isPodcastEpisodeId("pe_123"))
        assertFalse(isPodcastEpisodeId("pd_123"))
        assertFalse(isPodcastId("tr_123"))
        assertFalse(isPodcastId(null))
    }

    @Test
    fun `played threshold is exact 95 percent`() {
        assertTrue(isPodcastPlayed(95_000, 100_000))
        assertFalse(isPodcastPlayed(94_999, 100_000))
        assertTrue(isPodcastInProgress(94_999, 100_000))
        assertFalse(isPodcastInProgress(95_000, 100_000))
        assertFalse(isPodcastPlayed(1_000, 0))
        assertTrue(isPodcastInProgress(1_000, 0))
        assertFalse(isPodcastInProgress(0, 100_000))
        assertEquals(0L, podcastResumePositionMs(95_000, 100_000))
        assertEquals(50_000L, podcastResumePositionMs(50_000, 100_000))
        assertEquals(0L, podcastResumePositionMs(0, 100_000))
    }

    @Test
    fun `queue keeps show order and wraps both directions`() {
        val episodes = listOf(episode("pe_3"), episode("pe_2"), episode("pe_1"))
        val show = PodcastShow(id = "pd_show", title = "Шоу", author = "Автор")
        val (queue, index) = podcastQueue(episodes, "pe_2", show)!!
        assertEquals(listOf("pe_3", "pe_2", "pe_1"), queue.map { it.id })
        assertEquals(1, index)
        val song = queue[index]
        assertEquals("Шоу", song.album)
        assertEquals("Автор", song.artist)
        assertEquals("pd_show", song.albumId)
        assertEquals("pd_show", song.coverArt)
        assertEquals(100, song.duration)
        assertFalse(song.starred)

        assertEquals(2, podcastAdvanceIndex(1, 3, 1))
        assertEquals(0, podcastAdvanceIndex(2, 3, 1))
        assertEquals(0, podcastAdvanceIndex(1, 3, -1))
        assertEquals(2, podcastAdvanceIndex(0, 3, -1))
        assertEquals(0, podcastAdvanceIndex(0, 1, 1))
        assertNull(podcastAdvanceIndex(0, 0, 1))
        assertNull(podcastQueue(episodes, "pe_missing", show))
    }

    @Test
    fun `progress meter throttles at fifteen seconds and force sends`() {
        var now = 1_000L
        val meter = PodcastProgressMeter(intervalMs = 15_000L, nowMs = { now })
        assertTrue(meter.due("pe_1"))
        assertFalse(meter.due("pe_1"))
        now += 14_999
        assertFalse(meter.due("pe_1"))
        now += 1
        assertTrue(meter.due("pe_1"))
        now += 1
        assertTrue(meter.due("pe_1", force = true))
        // Смена выпуска — первый отчёт сразу.
        assertTrue(meter.due("pe_2"))
        assertFalse(meter.due("pe_2"))
        assertFalse(meter.due(" "))
    }

    @Test
    fun `speed is clamped and snapped to presets`() {
        assertEquals(listOf(0.5f, 0.75f, 1.0f, 1.25f, 1.5f, 1.75f, 2.0f), PODCAST_SPEED_PRESETS)
        assertEquals(0.5f, clampPodcastSpeed(-1f))
        assertEquals(2.0f, clampPodcastSpeed(5f))
        assertEquals(1.2f, clampPodcastSpeed(1.2f))
        assertEquals(1.25f, nearestPodcastSpeed(1.2f))
        assertEquals(1.5f, nearestPodcastSpeed(1.4f))
        assertEquals(1.0f, nearestPodcastSpeed(Float.NaN))
    }

    @Test
    fun `listen meter ignores podcast ids`() {
        val packets = mutableListOf<ListenPacket>()
        val meter = ListenMeter(send = { packets += it }, now = { 0L })
        meter.switchTo("pe_123")
        meter.play(0)
        // Даже большой тик не должен создать пакет для подкаста.
        meter.tick(60_000)
        meter.end(true)
        assertTrue(packets.isEmpty())
    }

    @Test
    fun `like downloads ignore podcasts even when enabled`() = runTest {
        val port = FakePodcastDownloads()
        val coordinator = LikeDownloads(
            downloads = port,
            enabled = MutableStateFlow(true),
            starred = { listOf(Song("pe_1", "Выпуск", null, null, null, null, null, 100, null, null, null, null, null, null, null, false)) },
            delayMs = 0L,
        )
        coordinator.onChanged(
            Song("pe_1", "Выпуск", null, null, null, null, null, 100, null, null, null, null, null, null, null, false),
            true,
        )
        coordinator.syncMissing(
            listOf(Song("pe_1", "Выпуск", null, null, null, null, null, 100, null, null, null, null, null, null, null, false)),
            emptySet(),
        )
        delay(10)
        assertTrue(port.enqueued.isEmpty())
    }

    private class FakePodcastDownloads : DownloadsPort {
        val enqueued = mutableListOf<Song>()
        override val downloadedIds: Flow<List<String>> = flowOf(emptyList())
        override val active: StateFlow<ActiveDownload?> = MutableStateFlow(null)
        override val totalSizeBytes: Flow<Long> = flowOf(0L)
        override val totalCount: Flow<Int> = flowOf(0)
        override fun downloadsFor(serverId: Long): Flow<List<Song>> = flowOf(emptyList())
        override suspend fun allDownloadedSongs(): List<Song> = emptyList()
        override fun enqueue(songs: List<Song>) { enqueued += songs }
        override suspend fun delete(songId: String) = Unit
        override fun cancel(songId: String) = Unit
        override suspend fun clearAll() = Unit
        override suspend fun wipeAll() = Unit
    }
}
