package com.ozgen.navicloud.playback

/**
 * Связывает `queueUid` текущего MediaItem с одной попыткой запуска трека.
 * Proxy-ретрай заменяет элемент (`replaceMediaItem`) и получает новый uid,
 * но это продолжение того же замера старта: исходное время клика не теряется
 * и второй sample `start` не пишется.
 */
class PlaybackAttemptTracker {
    private var measuredUid: String? = null
    private var replacementKeepsAttempt = false

    fun clearReplacement() {
        replacementKeepsAttempt = false
    }

    fun markRetryReplacement() {
        replacementKeepsAttempt = true
    }

    fun reset() {
        measuredUid = null
        replacementKeepsAttempt = false
    }

    /**
     * Возвращает true, если для этого uid начинается новый замер старта.
     */
    fun onCurrentItem(uid: String?, playWhenReady: Boolean): Boolean {
        if (uid == null) {
            reset()
            return false
        }
        if (uid == measuredUid) return false
        if (replacementKeepsAttempt) {
            measuredUid = uid
            replacementKeepsAttempt = false
            return false
        }
        if (!playWhenReady) return false
        measuredUid = uid
        return true
    }
}
