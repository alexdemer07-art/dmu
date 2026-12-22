package com.ozgen.navicloud.playback

import com.ozgen.navicloud.core.model.PodcastEpisode
import com.ozgen.navicloud.core.model.PodcastShow
import com.ozgen.navicloud.core.model.Song
import kotlin.math.abs

const val PODCAST_SHOW_PREFIX = "pd_"
const val PODCAST_EPISODE_PREFIX = "pe_"

val PODCAST_SPEED_PRESETS: List<Float> = listOf(0.5f, 0.75f, 1.0f, 1.25f, 1.5f, 1.75f, 2.0f)

fun isPodcastId(id: String?): Boolean =
    id != null && (id.startsWith(PODCAST_EPISODE_PREFIX) || id.startsWith(PODCAST_SHOW_PREFIX))

fun isPodcastEpisodeId(id: String?): Boolean =
    id != null && id.startsWith(PODCAST_EPISODE_PREFIX)

fun clampPodcastSpeed(speed: Float): Float = when {
    speed.isNaN() -> 1.0f
    else -> speed.coerceIn(0.5f, 2.0f)
}

fun nearestPodcastSpeed(speed: Float): Float {
    if (speed.isNaN()) return 1.0f
    return PODCAST_SPEED_PRESETS.minByOrNull { abs(it - speed) } ?: 1.0f
}

/** 95% длительности и больше — «Прослушано»; 0/неизвестная длительность — нет. */
fun isPodcastPlayed(positionMs: Long, durationMs: Long): Boolean =
    durationMs > 0 && positionMs.coerceAtLeast(0) * 100 >= durationMs * 95

fun isPodcastInProgress(positionMs: Long, durationMs: Long): Boolean =
    positionMs > 0 && !isPodcastPlayed(positionMs, durationMs)

fun podcastResumePositionMs(positionMs: Long, durationMs: Long): Long =
    if (isPodcastInProgress(positionMs, durationMs)) positionMs.coerceAtLeast(0) else 0L

fun podcastProgressFraction(positionMs: Long, durationMs: Long): Float {
    if (durationMs <= 0) return 0f
    return (positionMs.toDouble() / durationMs.toDouble()).coerceIn(0.0, 1.0).toFloat()
}

/** Выпуск → `Song` для существующего плеера; id остаётся `pe_...`, обложка — `pd_...`. */
fun podcastEpisodeToSong(episode: PodcastEpisode, show: PodcastShow? = null): Song {
    val durationSeconds = when {
        episode.durationMs > 0 -> ((episode.durationMs + 999) / 1000).toInt()
        episode.duration != null && episode.duration > 0 -> episode.duration
        else -> 0
    }
    return Song(
        id = episode.id,
        title = episode.title,
        album = episode.showTitle ?: show?.title,
        albumId = episode.showId,
        artist = episode.showAuthor ?: show?.author,
        artistId = null,
        coverArt = episode.showId,
        duration = durationSeconds,
        track = null,
        discNumber = null,
        year = null,
        bitRate = null,
        suffix = null,
        contentType = null,
        size = null,
        starred = false,
        resumePositionMs = podcastResumePositionMs(episode.positionMs, episode.durationMs),
    )
}

/**
 * Очередь подкаста: все выпуски шоу в порядке списка (свежие сверху), старт с выбранного.
 * Возвращает пару `(queue, startIndex)` или `null`, если выпуск не найден.
 */
fun podcastQueue(
    episodes: List<PodcastEpisode>,
    currentEpisodeId: String,
    show: PodcastShow? = null,
): Pair<List<Song>, Int>? {
    if (episodes.isEmpty()) return null
    val index = episodes.indexOfFirst { it.id == currentEpisodeId }
    if (index < 0) return null
    return episodes.map { podcastEpisodeToSong(it, show) } to index
}

/** Круговой переход в обе стороны: после последнего — первый, до первого — последний. */
fun podcastAdvanceIndex(currentIndex: Int, size: Int, step: Int = 1): Int? {
    if (size <= 0) return null
    val safeCurrent = currentIndex.coerceIn(0, size - 1)
    val raw = (safeCurrent + step) % size
    return if (raw < 0) raw + size else raw
}

/** Троттлинг `POST /api/podcasts/progress`: раз в 15 с и по явному событию. */
class PodcastProgressMeter(
    private val intervalMs: Long = 15_000L,
    private val nowMs: () -> Long = { System.currentTimeMillis() },
) {
    private var lastEpisodeId: String? = null
    private var lastSentAt: Long = 0L

    fun due(episodeId: String, force: Boolean = false): Boolean {
        if (episodeId.isBlank()) return false
        if (episodeId != lastEpisodeId) {
            lastEpisodeId = episodeId
            lastSentAt = 0L
        }
        val now = nowMs()
        if (force || lastSentAt == 0L || now - lastSentAt >= intervalMs) {
            lastSentAt = now
            return true
        }
        return false
    }

    fun reset() {
        lastEpisodeId = null
        lastSentAt = 0L
    }
}
