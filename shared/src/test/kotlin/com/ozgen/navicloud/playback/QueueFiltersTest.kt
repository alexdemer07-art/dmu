package com.ozgen.navicloud.playback

import com.ozgen.navicloud.core.model.Song
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull

class QueueFiltersTest {

    private fun song(id: String) = Song(
        id = id,
        title = "Track $id",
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

    private fun saved(ids: List<String>, index: Int, positionMs: Long = 42_000L) =
        QueueCore.RestoredQueue(
            songs = ids.map(::song),
            index = index,
            positionMs = positionMs,
            contextLabel = "wave",
        )

    @Test
    fun `restore filter removes all copies of disliked songs`() {
        val result = filterRestoredQueue(saved(listOf("tr_1", "tr_2", "tr_2", "tr_3"), index = 0), setOf("tr_2"))
        assertNotNull(result)
        assertEquals(listOf("tr_1", "tr_3"), result.songs.map { it.id })
        assertEquals(0, result.index)
        assertEquals(42_000L, result.positionMs)
        assertEquals("wave", result.contextLabel)
    }

    @Test
    fun `dislike before current shifts index and keeps position`() {
        val result = filterRestoredQueue(saved(listOf("tr_1", "tr_2", "tr_3"), index = 2), setOf("tr_1"))
        assertNotNull(result)
        assertEquals(listOf("tr_2", "tr_3"), result.songs.map { it.id })
        assertEquals(1, result.index)
        assertEquals(42_000L, result.positionMs)
    }

    @Test
    fun `disliked current moves to next survivor with zero position`() {
        val result = filterRestoredQueue(saved(listOf("tr_1", "tr_2", "tr_3"), index = 1), setOf("tr_2"))
        assertNotNull(result)
        assertEquals(listOf("tr_1", "tr_3"), result.songs.map { it.id })
        assertEquals(1, result.index)
        assertEquals(0L, result.positionMs)
    }

    @Test
    fun `disliked last current falls back to last survivor`() {
        val result = filterRestoredQueue(saved(listOf("tr_1", "tr_2"), index = 1), setOf("tr_2"))
        assertNotNull(result)
        assertEquals(listOf("tr_1"), result.songs.map { it.id })
        assertEquals(0, result.index)
        assertEquals(0L, result.positionMs)
    }

    @Test
    fun `all disliked returns null and empty saved is null`() {
        assertNull(filterRestoredQueue(saved(listOf("tr_1"), index = 0), setOf("tr_1")))
        assertNull(filterRestoredQueue(saved(emptyList(), index = 0), emptySet()))
    }

    @Test
    fun `shuffle cycle never repeats before whole queue is played`() {
        val uids = listOf("u1", "u2", "u3", "u4")
        val cycle = ShuffleCycle(pick = { 0 })
        val seen = mutableListOf<String>()
        var current: String? = null
        repeat(uids.size) {
            val index = cycle.nextIndex(uids, current)
            assertNotNull(index)
            current = uids[index]
            seen += current!!
            cycle.noteStarted(current)
        }
        assertEquals(uids.toSet(), seen.toSet())
        assertEquals(uids.size, seen.distinct().size)
    }

    @Test
    fun `shuffle cycle resets after exhaustion and never returns current immediately`() {
        val uids = listOf("u1", "u2", "u3")
        val cycle = ShuffleCycle(pick = { 0 })
        var current: String? = "u1"
        cycle.noteStarted(current)
        val firstRound = mutableListOf<String>()
        repeat(2) {
            val idx = cycle.nextIndex(uids, current)!!
            current = uids[idx]
            firstRound += current!!
            cycle.noteStarted(current)
        }
        assertEquals(setOf("u2", "u3"), firstRound.toSet())
        // Круг исчерпан: начинаем новый, но не с текущего.
        val nextIdx = cycle.nextIndex(uids, current)!!
        val nextUid = uids[nextIdx]
        assertTrue(nextUid != current)
        assertTrue(nextUid in uids)
    }

    @Test
    fun `shuffle cycle handles single track and new uids`() {
        val cycle = ShuffleCycle(pick = { 0 })
        assertNull(cycle.nextIndex(emptyList(), null))
        assertNull(cycle.nextIndex(listOf("u1"), "u1"))
        assertEquals(0, cycle.nextIndex(listOf("u1"), null))
        // Новый uid после старта круга ещё не играл и годен.
        val uids = listOf("u1", "u2", "u3")
        val picked = cycle.nextIndex(uids, "u1")!!
        assertEquals("u2", uids[picked])
    }

    private fun assertTrue(value: Boolean) {
        kotlin.test.assertTrue(value)
    }
}
