package com.ozgen.navicloud.playback

/**
 * Чистые правила очереди: что выкинуть при восстановлении и кого выбрать
 * следующим в круговом шафле. Ни движка, ни сети, ни времени — только данные.
 */

/**
 * Убирает из сохранённой очереди все треки с id из [dislikedIds].
 *
 * Индекс пересчитывается: если текущий уцелел — позиция сохраняется; если
 * текущий дизлайкнут — стартуем со следующего выжившего (а если после него
 * никого нет, с последнего оставшегося), позиция сбрасывается в 0. Пустой
 * результат — `null`: восстанавливать нечего.
 */
fun filterRestoredQueue(
    saved: QueueCore.RestoredQueue,
    dislikedIds: Set<String>,
): QueueCore.RestoredQueue? {
    if (saved.songs.isEmpty()) return null
    if (dislikedIds.isEmpty()) return saved

    val oldIndex = saved.index.coerceIn(0, saved.songs.lastIndex)
    val kept = saved.songs.withIndex().filter { (_, song) -> song.id !in dislikedIds }
    if (kept.isEmpty()) return null

    val sameCurrent = kept.indexOfFirst { (originalIndex, _) -> originalIndex == oldIndex }
    return if (sameCurrent >= 0) {
        saved.copy(
            songs = kept.map { (_, song) -> song },
            index = sameCurrent,
            positionMs = saved.positionMs,
        )
    } else {
        val next = kept.indexOfFirst { (originalIndex, _) -> originalIndex > oldIndex }
            .takeIf { it >= 0 }
            ?: kept.lastIndex
        saved.copy(
            songs = kept.map { (_, song) -> song },
            index = next,
            positionMs = 0L,
        )
    }
}

/**
 * Круговой порядок shuffle: каждый uid очереди играет один раз за круг.
 *
 * [pick] выбирает индекс из списка кандидатов (в тестах — детерминированно).
 * Текущий uid в кандидаты не входит; пропавшие из очереди uid забываются,
 * новые (добавленный кусок волны) входят в круг несыгранными.
 */
class ShuffleCycle(
    private val pick: (Int) -> Int = { kotlin.random.Random.nextInt(it) },
) {
    private val played = mutableSetOf<String>()

    /** Начать новый круг. */
    fun reset() {
        played.clear()
    }

    /** Запомнить uid, который начал играть (ручной выбор, старт контекста). */
    fun noteStarted(uid: String?) {
        if (!uid.isNullOrBlank()) played.add(uid)
    }

    /** Индекс следующего трека или `null`, если в очереди не из кого выбирать. */
    fun nextIndex(queueUids: List<String>, currentUid: String?): Int? {
        if (queueUids.isEmpty()) return null
        val existing = queueUids.toSet()
        played.retainAll(existing)

        var candidates = queueUids.indices.filter { index ->
            val uid = queueUids[index]
            uid != currentUid && uid !in played
        }
        if (candidates.isEmpty()) {
            // Круг закончился: начинаем новый, не повторяя текущий сразу.
            played.clear()
            candidates = queueUids.indices.filter { queueUids[it] != currentUid }
        }
        if (candidates.isEmpty()) return null

        val chosen = pick(candidates.size).coerceIn(0, candidates.lastIndex)
        val index = candidates[chosen]
        played.add(queueUids[index])
        return index
    }
}
