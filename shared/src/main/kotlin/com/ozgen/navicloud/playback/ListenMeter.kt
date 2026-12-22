package com.ozgen.navicloud.playback

/** Пакет точного времени прослушивания для `POST /api/listens`. */
data class ListenPacket(
    val trackId: String?,
    val seconds: Int,
    val completed: Boolean,
    /** true один раз на сессию трека, когда реально проиграно ≥30 секунд. */
    val qualified: Boolean = false,
)

/**
 * Счётчик реально проигранного медиавремени — порт `core/web/listen.mjs`.
 *
 * Считаем `min(Δ медиапозиции, Δ реального времени)`: перемотка не накручивает
 * минуты, пауза замораживает часы, а смена трека закрывает остаток старым id.
 * Чистая логика без сети и потоков — отправку делает вызывающий, поэтому
 * сломанная сеть не может помешать воспроизведению.
 */
class ListenMeter(
    private val send: (ListenPacket) -> Unit,
    private val chunkSeconds: Int = CHUNK_SECONDS,
    private val minSeconds: Int = MIN_SECONDS,
    private val now: () -> Long = { System.currentTimeMillis() },
) {
    private var trackId: String? = null
    private var lastPosMs: Long? = null
    private var lastWallMs: Long? = null
    private var pending = 0.0
    private var completed = false
    // Секунды всей сессии трека (не сбрасываются на паузе/пакете) и признак,
    // что qualified уже отправлен: сервер считает прослушивание ровно один раз.
    private var sessionSeconds = 0.0
    private var qualifiedSent = false

    private fun resetClock() {
        lastPosMs = null
        lastWallMs = null
    }

    private fun doFlush(): Boolean {
        val whole = pending.toInt()
        if (trackId == null || whole <= 0) return false
        if (whole < minSeconds) {
            pending = 0.0
            completed = false
            return false
        }
        val qualified = !qualifiedSent && sessionSeconds >= QUALIFY_SECONDS
        val packet = ListenPacket(
            trackId = trackId,
            seconds = whole.coerceAtMost(MAX_SECONDS),
            completed = completed,
            qualified = qualified,
        )
        pending -= whole.toDouble()
        completed = false
        return try {
            send(packet)
            if (qualified) qualifiedSent = true
            true
        } catch (_: Exception) {
            false
        }
    }

    /** Старт воспроизведения: с этой позиции начинаем считать. */
    fun play(positionMs: Long = 0L) {
        lastPosMs = positionMs
        lastWallMs = now()
    }

    /** Тик плеера: раз в ~секунду или на `timeupdate`. */
    fun tick(positionMs: Long) {
        val wall = now()
        val lastPos = lastPosMs
        val lastWall = lastWallMs
        if (lastPos == null || lastWall == null) {
            lastPosMs = positionMs
            lastWallMs = wall
            return
        }
        val media = positionMs - lastPos
        val real = (wall - lastWall) / 1000.0
        lastPosMs = positionMs
        lastWallMs = wall
        if (media <= 0 || real <= 0.0) return
        val counted = minOf(media / 1000.0, real)
        pending += counted
        sessionSeconds += counted
        if (pending >= chunkSeconds) doFlush()
    }

    /** Пауза, буферизация или сворачивание: часы замирают. */
    fun pause() {
        resetClock()
    }

    /** Трек доиграл. `false` — превью или трек не целиком. */
    fun end(wasCompleted: Boolean = true) {
        if (wasCompleted) {
            completed = true
        } else {
            // Превью/неполный трек не должен получить qualified даже в остатке.
            qualifiedSent = true
        }
        resetClock()
        doFlush()
    }

    /** Смена трека: остаток старого закрываем его же id. */
    fun switchTo(id: String?) {
        doFlush()
        val normalized = id?.trim()?.takeIf { it.isNotEmpty() }
        trackId = if (isPodcastId(normalized)) null else normalized
        pending = 0.0
        sessionSeconds = 0.0
        qualifiedSent = false
        completed = false
        resetClock()
    }

    /** Уточнили id в каталоге — остаток уйдёт под ним, это одно прослушивание. */
    fun retarget(id: String?) {
        if (!id.isNullOrBlank()) trackId = id.trim()
    }

    /** Отправить остаток сейчас (пауза, уход со страницы, остановка). */
    fun flush(): Boolean = doFlush()

    companion object {
        const val CHUNK_SECONDS = 30
        const val MIN_SECONDS = 5
        const val QUALIFY_SECONDS = 30.0
        private const val MAX_SECONDS = 3600
    }
}
