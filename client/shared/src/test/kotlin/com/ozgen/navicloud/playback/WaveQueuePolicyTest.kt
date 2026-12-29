package com.ozgen.navicloud.playback

import com.ozgen.navicloud.core.model.Song
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/**
 * Предзагрузка волны: старт сразу после активного куска, буфер у конца,
 * отброшенные поздние ответы, повтор после ошибки, офлайн без сети, дедуп и
 * окно exclude.
 */
class WaveQueuePolicyTest {

    private fun song(id: String) = Song(
        id = id,
        title = "Track $id",
        album = null,
        albumId = null,
        artist = null,
        artistId = null,
        coverArt = null,
        duration = 0,
        track = null,
        discNumber = null,
        year = null,
        bitRate = null,
        suffix = null,
        contentType = null,
        size = null,
        starred = false,
    )

    @Test
    fun `offline queue retains the selected duplicate`() {
        val original = listOf(song("a"), song("b"), song("a"))
        assertEquals(1, playbackStartIndex(original, original.filter { it.id == "a" }, 2))
    }

    @Test
    fun `audio prefetch stops on low reserve pause or metered network`() {
        assertTrue(canPrefetchAudio(true, 15_000, false, true))
        assertTrue(canPrefetchAudio(true, 15_000, true, false))
        assertFalse(canPrefetchAudio(true, 14_999, false, false))
        assertFalse(canPrefetchAudio(false, 20_000, false, false))
        assertFalse(canPrefetchAudio(true, 20_000, true, true))
    }

    private fun ids(range: IntRange) = range.map { "tr_$it" }

    @Test
    fun `prefetch starts immediately after active chunk and dedupes ids`() = runBlocking {
        val policy = WaveQueuePolicy(chunkSize = 50)
        val queue = ids(1..50)
        var requestedExclude: List<String> = emptyList()
        var calls = 0

        val ok = policy.prefetchIfNeeded(
            context = PlaybackContext.Wave(),
            queueIds = queue,
            offline = false,
        ) { _, exclude, chunk ->
            calls++
            requestedExclude = exclude
            assertEquals(50, chunk)
            listOf(song("tr_50"), song("tr_51"), song("tr_51"), song("tr_52"))
        }

        assertTrue(ok)
        assertEquals(1, calls)
        assertEquals(queue, requestedExclude)
        assertEquals(listOf("tr_51", "tr_52"), policy.buffered().map { it.id })
        assertTrue(policy.hasBuffer())
    }

    @Test
    fun `exclude window keeps only the last 200 queue ids`() = runBlocking {
        val policy = WaveQueuePolicy()
        val queue = ids(1..260)
        var seen: List<String> = emptyList()

        policy.prefetchIfNeeded(
            context = PlaybackContext.Wave(seedTrackId = "tr_777"),
            queueIds = queue,
            offline = false,
        ) { context, exclude, _ ->
            assertEquals("tr_777", context.seedTrackId)
            seen = exclude
            listOf(song("tr_999"))
        }

        assertEquals(200, seen.size)
        assertEquals("tr_61", seen.first())
        assertEquals("tr_260", seen.last())
    }

    @Test
    fun `append is due only near the end of the active queue`() {
        val policy = WaveQueuePolicy()
        assertFalse(policy.shouldAppend(queueSize = 50, currentIndex = 46))
        assertTrue(policy.shouldAppend(queueSize = 50, currentIndex = 47))
        assertTrue(policy.shouldAppend(queueSize = 50, currentIndex = 49))
        assertFalse(policy.shouldAppend(queueSize = 0, currentIndex = 0))
    }

    @Test
    fun `take buffer filters ids already in queue and clears the buffer`() = runBlocking {
        val policy = WaveQueuePolicy(chunkSize = 4)
        policy.prefetchIfNeeded(PlaybackContext.Wave(), ids(1..5), offline = false) { _, _, _ ->
            listOf(song("tr_5"), song("tr_6"), song("tr_7"))
        }

        val taken = policy.takeBuffer(existingIds = setOf("tr_5", "tr_1"))

        assertEquals(listOf("tr_6", "tr_7"), taken.map { it.id })
        assertFalse(policy.hasBuffer())
        assertTrue(policy.takeBuffer(emptySet()).isEmpty())
    }

    @Test
    fun `station passes its key and allows repeats from old queue tail`() = runBlocking {
        val policy = WaveQueuePolicy(chunkSize = 4)
        val queue = ids(1..3)
        var seenStation: String? = null
        val ok = policy.prefetchIfNeeded(
            context = PlaybackContext.Wave(station = "work"),
            queueIds = queue,
            offline = false,
        ) { context, _, _ ->
            seenStation = context.station
            listOf(song("tr_1"), song("tr_2"), song("tr_2"), song("tr_4"))
        }

        assertTrue(ok)
        assertEquals("work", seenStation)
        assertEquals(
            listOf("tr_1", "tr_2", "tr_4"),
            policy.takeBuffer(existingIds = queue.toSet(), allowExisting = true).map { it.id },
        )
    }

    @Test
    fun `purge drops only blocked buffered ids`() = runBlocking {
        val policy = WaveQueuePolicy(chunkSize = 5)
        policy.prefetchIfNeeded(PlaybackContext.Wave(), ids(1..3), offline = false) { _, _, _ ->
            listOf(song("tr_4"), song("tr_5"), song("tr_6"))
        }

        policy.purge(setOf("tr_5"))

        assertEquals(listOf("tr_4", "tr_6"), policy.buffered().map { it.id })
        assertTrue(policy.hasBuffer())

        policy.purge(setOf("tr_4", "tr_6"))
        assertFalse(policy.hasBuffer())
        assertTrue(policy.buffered().isEmpty())
    }

    @Test
    fun `stale response after reset is discarded`() = runBlocking {
        val policy = WaveQueuePolicy()
        val gate = CompletableDeferred<List<Song>>()
        val first = async {
            policy.prefetchIfNeeded(PlaybackContext.Wave(), ids(1..10), offline = false) { _, _, _ ->
                gate.await()
            }
        }
        kotlinx.coroutines.yield()
        // Запрос в полёте; пока он висит, пользователь сменил контекст/refresh.
        assertTrue(policy.isInFlight())
        policy.reset()
        assertFalse(policy.isInFlight())
        gate.complete(listOf(song("tr_old")))
        assertFalse(first.await())
        assertFalse(policy.hasBuffer(), "поздний ответ старого поколения выброшен")

        // Новый контекст сразу может просить свой кусок.
        assertTrue(
            policy.prefetchIfNeeded(PlaybackContext.Wave(seedTrackId = "tr_7"), ids(1..10), offline = false) { _, _, _ ->
                listOf(song("tr_new"))
            },
        )
        assertEquals(listOf("tr_new"), policy.buffered().map { it.id })
    }

    @Test
    fun `error does not throw and next call retries`() = runBlocking {
        val policy = WaveQueuePolicy()
        val queue = ids(1..10)
        var calls = 0

        val failed = policy.prefetchIfNeeded(PlaybackContext.Wave(), queue, offline = false) { _, _, _ ->
            calls++
            throw IllegalStateException("network down")
        }
        assertFalse(failed)
        assertFalse(policy.isInFlight())
        assertFalse(policy.hasBuffer())

        val ok = policy.prefetchIfNeeded(PlaybackContext.Wave(), queue, offline = false) { _, _, _ ->
            calls++
            listOf(song("tr_11"))
        }
        assertTrue(ok)
        assertEquals(2, calls)
        assertEquals(listOf("tr_11"), policy.buffered().map { it.id })
    }

    @Test
    fun `offline never calls network`() = runBlocking {
        val policy = WaveQueuePolicy()
        var calls = 0
        val ok = policy.prefetchIfNeeded(PlaybackContext.Wave(), ids(1..10), offline = true) { _, _, _ ->
            calls++
            listOf(song("tr_11"))
        }
        assertFalse(ok)
        assertEquals(0, calls)
        assertFalse(policy.isInFlight())
    }

    @Test
    fun `non wave contexts are ignored`() = runBlocking {
        val policy = WaveQueuePolicy()
        var calls = 0
        val ok = policy.prefetchIfNeeded(PlaybackContext.Album("a1", "ar1"), ids(1..10), offline = false) { _, _, _ ->
            calls++
            listOf(song("tr_11"))
        }
        assertFalse(ok)
        assertEquals(0, calls)
    }

    @Test
    fun `second prefetch while in flight is ignored and buffer prevents duplicates`() = runBlocking {
        val policy = WaveQueuePolicy()
        val gate = CompletableDeferred<List<Song>>()
        var calls = 0
        val first = async {
            policy.prefetchIfNeeded(PlaybackContext.Wave(), ids(1..10), offline = false) { _, _, _ ->
                calls++
                gate.await()
            }
        }
        kotlinx.coroutines.yield()
        val second = policy.prefetchIfNeeded(PlaybackContext.Wave(), ids(1..10), offline = false) { _, _, _ ->
            calls++
            listOf(song("tr_99"))
        }
        assertFalse(second)
        gate.complete(listOf(song("tr_11")))
        assertTrue(first.await())
        assertEquals(1, calls)

        val again = policy.prefetchIfNeeded(PlaybackContext.Wave(), ids(1..10), offline = false) { _, _, _ ->
            calls++
            listOf(song("tr_12"))
        }
        assertTrue(again)
        assertEquals(1, calls, "пока буфер не забрали, повторно в сеть не ходим")
    }
}
