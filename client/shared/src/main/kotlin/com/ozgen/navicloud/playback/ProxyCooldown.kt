package com.ozgen.navicloud.playback

/** Храним отказ CDN только в памяти и только для сети, в которой он произошёл. */
class ProxyCooldown(
    private val network: () -> Any?,
    private val nowMs: () -> Long = { System.nanoTime() / 1_000_000L },
) {
    private var failedNetwork: Any? = null
    private var deadline = 0L

    @Synchronized
    fun markFailure() {
        failedNetwork = network()
        deadline = nowMs() + 10 * 60_000L
    }

    @Synchronized
    fun useProxy(): Boolean {
        val failed = failedNetwork ?: return false
        if (nowMs() < deadline && failed == network()) return true
        failedNetwork = null
        return false
    }
}
