package com.ozgen.navicloud.core.model

import kotlinx.serialization.Serializable

/**
 * Объяснение волны с сервера: режим (откуда семена) и жанровые метки.
 * Пусто у старого сервера — это норма, а не ошибка.
 */
@Serializable
data class WaveSeed(
    val mode: String? = null,
    val tags: List<String> = emptyList(),
)

/** Волна вместе с объяснением: треки без seed — обычный ответ старой сборки сервера. */
@Serializable
data class Wave(
    val songs: List<Song> = emptyList(),
    val seed: WaveSeed? = null,
)

/** Смысл строки под волной; текст подставляет UI, потому что он знает язык. */
sealed interface WaveNote {
    data class Tags(val tags: List<String>) : WaveNote
    data object ChartHint : WaveNote
    data object None : WaveNote
}

/**
 * Что показать под волной. Порядок решений важен:
 * 1) seed нет — старый сервер, объяснять нечего;
 * 2) chart — метки тут ничего не объясняют, честнее сказать про историю;
 * 3) метки есть — показываем их;
 * 4) иначе молчим: пустая строка хуже её отсутствия.
 */
fun waveNote(seed: WaveSeed?): WaveNote {
    if (seed == null) return WaveNote.None
    if (seed.mode == "chart") return WaveNote.ChartHint
    val tags = seed.tags.map { it.trim() }.filter { it.isNotEmpty() }.distinct()
    return if (tags.isEmpty()) WaveNote.None else WaveNote.Tags(tags)
}
