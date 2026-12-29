package com.ozgen.navicloud.playback

import kotlin.test.Test
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class ProxyCooldownTest {
    @Test
    fun `route expires after ten minutes or on network change`() {
        var time = 0L
        var network: String? = "wifi"
        val route = ProxyCooldown({ network }, { time })
        assertFalse(route.useProxy())
        route.markFailure()
        time = 599_999L
        assertTrue(route.useProxy())
        time++
        assertFalse(route.useProxy())
        route.markFailure()
        network = "mobile"
        assertFalse(route.useProxy())
        network = "wifi"
        assertFalse(route.useProxy())
        network = null
        route.markFailure()
        assertFalse(route.useProxy())
    }
}
