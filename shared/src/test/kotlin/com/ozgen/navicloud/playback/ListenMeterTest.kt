package com.ozgen.navicloud.playback

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

private class FakeClock(var ms: Long = 0L) {
    fun advance(seconds: Double) {
        ms += (seconds * 1000).toLong()
    }
}

class ListenMeterTest {
    private val clock = FakeClock()
    private val packets = mutableListOf<ListenPacket>()
    private val meter = ListenMeter(send = { packets += it }, now = { clock.ms })

    private fun listen(trackId: String, seconds: Int) {
        meter.switchTo(trackId)
        meter.play(0)
        var pos = 0L
        repeat(seconds) {
            clock.advance(1.0)
            pos += 1000
            meter.tick(pos)
        }
    }

    @Test
    fun sends_chunk_after_thirty_seconds_of_real_playback() {
        listen("tr_1", 31)

        assertEquals(1, packets.size)
        assertEquals(ListenPacket("tr_1", 30, false, qualified = true), packets[0])
    }

    @Test
    fun forward_seek_does_not_inflate_listened_time() {
        meter.switchTo("tr_1")
        meter.play(0)
        // Перемотка на минуту за секунду реального времени: считаем секунду.
        clock.advance(1.0)
        meter.tick(60_000)
        clock.advance(4.0)
        meter.tick(64_000)
        clock.advance(1.0)
        meter.tick(65_000)
        meter.flush()

        assertEquals(listOf(ListenPacket("tr_1", 6, false, qualified = false)), packets)
    }

    @Test
    fun pause_freezes_clock_and_flush_drops_tiny_remainder() {
        meter.switchTo("tr_1")
        meter.play(0)
        clock.advance(3.0)
        meter.tick(3_000)
        meter.pause()
        clock.advance(60.0)
        meter.tick(3_000)
        assertFalse(meter.flush())
        assertTrue(packets.isEmpty())

        meter.play(3_000)
        clock.advance(5.0)
        meter.tick(8_000)
        assertTrue(meter.flush())
        assertEquals(listOf(ListenPacket("tr_1", 5, false, qualified = false)), packets)
    }

    @Test
    fun switching_track_closes_previous_with_its_own_id() {
        listen("tr_1", 7)
        clock.advance(5.0)
        meter.switchTo("tr_2")

        assertEquals(1, packets.size)
        assertEquals("tr_1", packets[0].trackId)
        assertTrue(packets[0].seconds >= 7)

        // После switchTo часы сброшены; новый трек считается отдельно.
        meter.play(0)
        clock.advance(6.0)
        meter.tick(6_000)
        meter.flush()
        assertEquals(2, packets.size)
        assertEquals("tr_2", packets[1].trackId)
        assertEquals(6, packets[1].seconds)
    }

    @Test
    fun end_marks_completed_only_when_track_finished() {
        listen("tr_1", 5)
        meter.end(true)
        listen("tr_2", 5)
        meter.end(false)
        listen("tr_3", 4)
        assertFalse(meter.flush(), "меньше пяти секунд — не замер")

        assertEquals(
            listOf(
                ListenPacket("tr_1", 5, true),
                ListenPacket("tr_2", 5, false),
            ),
            packets,
        )
    }

    @Test
    fun retarget_flushes_pending_under_catalog_id() {
        listen("preview-1", 5)
        meter.retarget("tr_99")
        meter.switchTo("tr_2")
        meter.play(0)
        clock.advance(6.0)
        meter.tick(6_000)
        meter.flush()

        assertEquals("tr_99", packets[0].trackId)
        assertEquals("tr_2", packets[1].trackId)
        assertEquals(2, packets.size)
    }

    @Test
    fun qualified_is_sent_once_after_thirty_seconds_and_reset_on_switch() {
        meter.switchTo("tr_1")
        meter.play(0)
        var pos = 0L
        repeat(75) {
            clock.advance(1.0)
            pos += 1000
            meter.tick(pos)
        }
        assertEquals(2, packets.size)
        assertTrue(packets[0].qualified)
        assertFalse(packets[1].qualified)

        meter.switchTo("tr_2")
        meter.play(0)
        pos = 0L
        repeat(35) {
            clock.advance(1.0)
            pos += 1000
            meter.tick(pos)
        }
        // switchTo закрыл остаток старого трека (15 с), затем новый трек дал свой пакет.
        assertEquals(4, packets.size)
        assertFalse(packets[2].qualified)
        assertEquals("tr_2", packets[3].trackId)
        assertTrue(packets[3].qualified)
    }

    @Test
    fun skip_before_thirty_seconds_is_not_qualified() {
        meter.switchTo("tr_1")
        meter.play(0)
        var pos = 0L
        repeat(20) {
            clock.advance(1.0)
            pos += 1000
            meter.tick(pos)
        }
        meter.switchTo("tr_2")
        assertEquals(1, packets.size)
        assertEquals("tr_1", packets[0].trackId)
        assertFalse(packets[0].qualified)
    }

    @Test
    fun preview_end_never_qualifies_remainder() {
        meter.switchTo("tr_1")
        meter.play(0)
        var pos = 0L
        repeat(25) {
            clock.advance(1.0)
            pos += 1000
            meter.tick(pos)
        }
        meter.end(false)
        assertEquals(1, packets.size)
        assertFalse(packets[0].qualified)
    }

    @Test
    fun blank_track_id_is_not_counted() {
        meter.switchTo("  ")
        meter.play(0)
        clock.advance(10.0)
        meter.tick(10_000)
        assertFalse(meter.flush())
        assertTrue(packets.isEmpty())
    }
}
