package com.ozgen.navicloud.playback

import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.WAVE_CHUNK_SIZE
import com.ozgen.navicloud.data.WAVE_EXCLUDE_LIMIT
import kotlinx.coroutines.CancellationException

/** Сколько треков остаётся до конца активного куска, когда пора подклеивать буфер. */
const val WAVE_APPEND_LEAD = 3

/** Id последних `WAVE_EXCLUDE_LIMIT` треков очереди: их нельзя повторять в новом куске. */
fun waveExcludeWindow(
    queueIds: List<String>,
    limit: Int = WAVE_EXCLUDE_LIMIT,
): List<String> =
    queueIds.asSequence()
        .filter { it.isNotBlank() }
        .toList()
        .takeLast(limit.coerceAtLeast(1))

/** Убирает из нового куска id, уже стоящие в очереди, дубли и всё сверх размера куска. */
fun mergeWaveChunk(
    existingIds: Set<String>,
    incoming: List<Song>,
    chunkSize: Int = WAVE_CHUNK_SIZE,
    allowExisting: Boolean = false,
): List<Song> {
    // Станции при завороте по кругу разрешено повторять треки из старой части
    // очереди; внутри одного куска дубли всё равно отбрасываются.
    val seen = if (allowExisting) mutableSetOf() else existingIds.toMutableSet()
    val out = ArrayList<Song>(chunkSize)
    for (song in incoming) {
        if (out.size >= chunkSize) break
        if (song.id.isBlank() || !seen.add(song.id)) continue
        out += song
    }
    return out
}

/**
 * Политика предзагрузки следующего куска волны. Никаких потоков и плеера:
 * только поколение контекста, буфер и чистое решение, когда просить сервер.
 *
 * Контроллеры (Android и desktop) держат по одному экземпляру:
 * - после старта/получения активного куска вызывают [prefetchIfNeeded] — запрос
 *   уходит сразу, не дожидаясь конца списка;
 * - когда [shouldAppend] истинно и [hasBuffer], забирают кусок через [takeBuffer];
 * - смена контекста/стоп/ручной refresh зовут [reset]: поздний ответ старого
 *   поколения будет выброшен;
 * - ошибка сети не бросается наружу: буфер пуст, [isInFlight] сбрасывается, и
 *   следующий вызов снова пробует загрузить.
 */
class WaveQueuePolicy(
    private val chunkSize: Int = WAVE_CHUNK_SIZE,
    private val appendLead: Int = WAVE_APPEND_LEAD,
    private val excludeLimit: Int = WAVE_EXCLUDE_LIMIT,
) {
    private var generation: Long = 0L
    private var buffer: List<Song> = emptyList()
    private var inFlightGeneration: Long? = null

    fun currentGeneration(): Long = generation
    fun hasBuffer(): Boolean = buffer.isNotEmpty()
    fun buffered(): List<Song> = buffer
    fun isInFlight(): Boolean = inFlightGeneration == generation

    /** Новая сессия волны: старый буфер и ответы в полёте становятся недействительны. */
    fun reset() {
        generation += 1
        buffer = emptyList()
    }

    /** Пора подклеивать буфер: до конца активной очереди осталось ≤ [appendLead] треков. */
    fun shouldAppend(queueSize: Int, currentIndex: Int): Boolean =
        queueSize > 0 && currentIndex >= 0 && currentIndex >= queueSize - appendLead

    /** Забрать буфер для очереди, отбросив то, что уже успело туда попасть. */
    fun takeBuffer(existingIds: Set<String>, allowExisting: Boolean = false): List<Song> {
        val ready = mergeWaveChunk(existingIds, buffer, chunkSize, allowExisting)
        buffer = emptyList()
        return ready
    }

    /** Убрать из буфера треки, которые человек дизлайкнул, пока они ждали очереди. */
    fun purge(blockedIds: Set<String>) {
        if (buffer.isEmpty() || blockedIds.isEmpty()) return
        buffer = buffer.filterNot { it.id in blockedIds }
    }

    /** Забыть буфер, если владелец сам отказался его подклеивать (например, ручной стоп). */
    fun dropBuffer() {
        buffer = emptyList()
    }

    /**
     * Просит следующий кусок, если он нужен и его ещё нет: сразу после старта
     * активного куска или повторно после ошибки/пустого ответа.
     *
     * Возвращает `true`, если после вызова в буфере есть треки. `offline=true`
     * и не-волновой контекст сеть не трогают.
     */
    suspend fun prefetchIfNeeded(
        context: PlaybackContext?,
        queueIds: List<String>,
        offline: Boolean,
        force: Boolean = false,
        fetch: suspend (context: PlaybackContext.Wave, exclude: List<String>, chunk: Int) -> List<Song>,
    ): Boolean {
        val wave = context as? PlaybackContext.Wave ?: return false
        if (offline || queueIds.isEmpty()) return false
        if (inFlightGeneration == generation) return false
        if (buffer.isNotEmpty() && !force) return buffer.isNotEmpty()

        val capturedGeneration = generation
        val existingIds = queueIds.toSet()
        val exclude = waveExcludeWindow(queueIds, excludeLimit)
        val allowExisting = wave.station != null
        inFlightGeneration = capturedGeneration
        try {
            val incoming = fetch(wave, exclude, chunkSize)
            if (capturedGeneration == generation) {
                buffer = mergeWaveChunk(existingIds, incoming, chunkSize, allowExisting)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            // Сеть/сервер недоступны: плеер продолжает играть текущий кусок,
            // следующий вызов prefetchIfNeeded повторит попытку.
        } finally {
            if (inFlightGeneration == capturedGeneration) {
                inFlightGeneration = null
            }
        }
        return capturedGeneration == generation && buffer.isNotEmpty()
    }
}
