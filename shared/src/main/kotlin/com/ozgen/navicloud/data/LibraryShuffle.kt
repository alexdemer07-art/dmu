package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.Song

/**
 * Треки для кнопки «Перемешать всё» в библиотеке.
 *
 * Библиотека = лайки: онлайн играем только `starred`, офлайн — только
 * скачанные из них. Если список лайков ещё не загружен, офлайн остаётся
 * текущий фолбэк на скачанное; онлайн тоже не подсовываем чужой каталог.
 */
fun libraryShuffleSongs(
    starred: List<Song>?,
    downloads: List<Song>,
    offline: Boolean,
): List<Song> {
    if (!offline) return favoritesForDisplay(starred, downloads, offline = false)
    if (starred == null) return downloads
    val liked = starred.map { it.id }.toHashSet()
    return downloads.filter { it.id in liked }
}
