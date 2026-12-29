package com.ozgen.navicloud.playback

import com.ozgen.navicloud.data.WAVE_WARM_AHEAD
import com.ozgen.navicloud.core.model.Song

/** При повторяющихся id сохраняем выбранное вхождение, в том числе после офлайн-фильтра. */
fun playbackStartIndex(original: List<Song>, playable: List<Song>, index: Int): Int {
    val target = original.getOrNull(index) ?: return 0
    if (original === playable) return index
    val occurrence = original.take(index).count { it.id == target.id }
    return playable.indices.filter { playable[it].id == target.id }.getOrNull(occurrence) ?: 0
}

fun canPrefetchAudio(playing: Boolean, bufferedMs: Long, metered: Boolean, wifiOnly: Boolean) =
    playing && bufferedMs >= 15_000 && (!metered || !wifiOnly)

/**
 * DMU wave is endless radio by definition: starting it turns autoplay on, so the
 * queue refills instead of stopping after the first chunk. For every other
 * context the user's current autoplay setting is left untouched.
 */
fun endlessAfterPlay(previous: Boolean, context: PlaybackContext?): Boolean =
    previous || context is PlaybackContext.Wave

/**
 * Continuation keeps the same context: personal wave stays personal, "wave by
 * track" stays around its seed track, artist radio stays around its artist.
 * `currentArtistId` больше не подменяет сид — дрейф по жанрам был багом.
 */
@Suppress("UNUSED_PARAMETER")
fun PlaybackContext?.continuationFor(currentArtistId: String?): PlaybackContext? = this

/**
 * Один автоматический повтор сборки волны, если первый запрос вернул пустоту
 * (холодный сервер/таймаут/VPS не успел): ручной «Обновить» обычно сразу играет.
 */
fun shouldRetryWaveFetch(songsEmpty: Boolean, attempt: Int): Boolean =
    songsEmpty && attempt == 0

/** Дизлайк включён (а не снят) → сразу переходим к следующему треку. */
fun shouldSkipAfterDislike(nowDisliked: Boolean): Boolean = nowDisliked

/** Сколько подряд битых треков ещё пробуем пропустить, прежде чем остановиться. */
const val MAX_CONSECUTIVE_PLAYBACK_ERRORS = 3

enum class PlaybackErrorAction { RETRY_VIA_PROXY, PAUSE, SKIP_NEXT }

/**
 * Что делать при ошибке воспроизведения:
 * - прямой HTTP-стрим — один повтор того же трека через серверный proxy;
 * - сетевая/IO-ошибка (код 2000..2999) — пауза, а не перебор всей очереди;
 * - битый не-сетевой источник — пропуск следующего, но не больше
 *   [MAX_CONSECUTIVE_PLAYBACK_ERRORS] подряд.
 */
fun playbackErrorAction(
    isNetworkError: Boolean,
    canRetryProxy: Boolean,
    consecutiveErrors: Int,
    queueSize: Int,
): PlaybackErrorAction = when {
    canRetryProxy -> PlaybackErrorAction.RETRY_VIA_PROXY
    isNetworkError -> PlaybackErrorAction.PAUSE
    queueSize <= 1 || consecutiveErrors >= MAX_CONSECUTIVE_PLAYBACK_ERRORS ->
        PlaybackErrorAction.PAUSE
    else -> PlaybackErrorAction.SKIP_NEXT
}

/** Вход во вкладку «Волна» с уже выбранной волной: открыть полноэкранный плеер. */
fun shouldExpandPlayerOnWaveEntry(
    currentContext: PlaybackContext?,
    hasCurrentTrack: Boolean,
): Boolean = hasCurrentTrack && currentContext is PlaybackContext.Wave &&
    currentContext.station == null

/** Волна уже в плеере, но поставлена на паузу — вход на вкладку продолжает её. */
fun shouldResumePausedWaveOnEntry(
    currentContext: PlaybackContext?,
    hasCurrentTrack: Boolean,
    isPlaying: Boolean,
    isBuffering: Boolean,
): Boolean = currentContext is PlaybackContext.Wave &&
    currentContext.station == null &&
    hasCurrentTrack && !isPlaying && !isBuffering

/** Контекст «радио артиста»: волна с сидом артиста, дозаправка держит тот же сид. */
fun artistRadioContext(artistId: String): PlaybackContext.Wave =
    PlaybackContext.Wave(seedArtistId = artistId)

/**
 * Автозапуск волны при входе на вкладку: стартуем только после успешной
 * загрузки непустого потока и только один раз. Если текущий контекст — Wave
 * и трек уже выбран (играет или поставлен на ручную паузу), не трогаем плеер.
 */
fun shouldAutoStartWave(
    loaded: Boolean,
    hasSongs: Boolean,
    autoStarted: Boolean,
    currentContext: PlaybackContext?,
    hasCurrentTrack: Boolean,
): Boolean = loaded && hasSongs && !autoStarted &&
    !(currentContext is PlaybackContext.Wave && currentContext.station == null && hasCurrentTrack)

/**
 * Track ids the server should pre-resolve for the next tracks in the queue.
 * Skips the currently playing track, caps the look-ahead at [ahead] and drops
 * blanks/duplicates so a refilled chunk is warmed in one request.
 */
fun warmAheadIds(
    queueIds: List<String>,
    currentIndex: Int,
    ahead: Int = WAVE_WARM_AHEAD,
): List<String> {
    if (ahead <= 0) return emptyList()
    val start = (currentIndex + 1).coerceAtLeast(0)
    if (start >= queueIds.size) return emptyList()
    val end = minOf(queueIds.size, start + ahead)
    return queueIds.subList(start, end)
        .filter { it.isNotBlank() }
        .distinct()
}

/**
 * Гибридный стрим с `fallback=1`: музыка `/rest/stream` или выпуск подкаста
 * `/api/podcasts/episodes/{id}/stream`. Только такие ответы можно переводить
 * на `proxy=1` и отличать от ошибки Subsonic с HTTP 200.
 */
fun isFallbackStreamEndpoint(path: String, fallback: String?): Boolean =
    fallback == "1" && (
        path.endsWith("/rest/stream") ||
            (path.contains("/podcasts/episodes/") && path.endsWith("/stream"))
        )

/** Фолбэк-флаг стрима: просить сервер проксировать звук, если прямой CDN не играет. */
fun withProxyStreamFlag(url: String): String {
    if (isProxiedStreamUrl(url)) return url
    val separator = if (url.contains('?')) '&' else '?'
    return "$url${separator}proxy=1"
}

fun isProxiedStreamUrl(url: String): Boolean =
    Regex("""[?&]proxy=1(?:&|$)""").containsMatchIn(url)
