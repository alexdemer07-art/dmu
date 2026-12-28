package com.ozgen.navicloud.playback

import com.ozgen.navicloud.core.model.Song

/**
 * The slice of [com.ozgen.navicloud.data.MusicRepository] a player needs.
 * Keeping it as a port lets a player be tested with a fake source instead of a live server.
 */
interface PlaybackMedia {
    suspend fun streamUrl(songId: String, maxKbps: Int? = null, format: String? = null): String
    suspend fun coverArtUrl(coverArtId: String?, size: Int? = null): String?
    suspend fun scrobble(songId: String, submission: Boolean)
    suspend fun reportListen(
        trackId: String?,
        seconds: Int,
        completed: Boolean,
        qualified: Boolean = false,
    )

    /** Локальное зеркало запретов (без сети): что нельзя возвращать в очередь. */
    suspend fun dislikedIds(): Set<String> = emptySet()

    /** Прогресс подкаста; ошибка записи не должна ломать воспроизведение. */
    suspend fun reportPodcastProgress(episodeId: String, positionMs: Long, durationMs: Long) {}
}

/** The slice of [QueueCore] a player needs; a fake lets playback failure rules run offline. */
interface PlaybackQueue {
    suspend fun isOffline(): Boolean
    suspend fun warm(ids: List<String>)
    suspend fun filterForOffline(songs: List<Song>): List<Song>
    suspend fun fetchContinuation(
        context: PlaybackContext?,
        chunk: Int = 20,
        excludeIds: Collection<String> = emptyList(),
    ): List<Song>
    suspend fun persist(
        songs: List<Song>,
        index: Int,
        positionMs: Long,
        contextLabel: String?,
        context: PlaybackContext? = null,
        endless: Boolean = false,
        shuffle: Boolean = false,
    )
    suspend fun restore(): QueueCore.RestoredQueue?
    suspend fun clearPersisted()
}
