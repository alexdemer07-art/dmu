package com.ozgen.navicloud.playback

import kotlin.test.Test
import kotlin.test.assertEquals

class QueueBoundsTest {

    @Test
    fun `queue within limit is not trimmed`() {
        assertEquals(0, queuePrefixToDrop(queueSize = 10, currentIndex = 5, maxSize = 300))
        assertEquals(0, queuePrefixToDrop(queueSize = 300, currentIndex = 299, maxSize = 300))
    }

    @Test
    fun `long queue drops old prefix and keeps current plus tail`() {
        // 315 треков, текущий на конце; лишние 15 снимаем с начала.
        assertEquals(15, queuePrefixToDrop(queueSize = 315, currentIndex = 294, maxSize = 300))
    }

    @Test
    fun `never drops current or upcoming items`() {
        // Текущий в самом начале: снимать можно только то, что перед ним (ничего).
        assertEquals(0, queuePrefixToDrop(queueSize = 500, currentIndex = 0, maxSize = 300))
        assertEquals(10, queuePrefixToDrop(queueSize = 500, currentIndex = 10, maxSize = 300))
    }

    @Test
    fun `disabled or non-positive limit leaves queue untouched`() {
        assertEquals(0, queuePrefixToDrop(queueSize = 1000, currentIndex = 500, maxSize = 0))
        assertEquals(0, queuePrefixToDrop(queueSize = 1000, currentIndex = 500, maxSize = -1))
    }
}
