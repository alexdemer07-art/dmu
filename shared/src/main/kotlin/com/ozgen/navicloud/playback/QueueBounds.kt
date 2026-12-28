package com.ozgen.navicloud.playback

/** Потолок очереди: старые проигранные записи подрезаются, текущий и хвост остаются. */
const val MAX_QUEUE_TRACKS = 300

/**
 * Сколько элементов с начала очереди можно снять, чтобы уложиться в [maxSize].
 * Текущий элемент и всё, что после него, не трогаем; поэтому сдвиг индекса
 * всегда безопасен: новый индекс = старый - результат.
 */
fun queuePrefixToDrop(
    queueSize: Int,
    currentIndex: Int,
    maxSize: Int = MAX_QUEUE_TRACKS,
): Int {
    if (maxSize <= 0 || queueSize <= maxSize) return 0
    val current = currentIndex.coerceIn(0, (queueSize - 1).coerceAtLeast(0))
    return minOf(queueSize - maxSize, current)
}
