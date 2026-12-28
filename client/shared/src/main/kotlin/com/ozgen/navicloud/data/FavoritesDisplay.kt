package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.Song

/**
 * Что показывает вкладка «Любимое» в библиотеке.
 *
 * В офлайне и когда серверный список не загрузился (нет сети, протух кэш,
 * сменился префикс после обновления) источник истины — скачанные на устройство
 * треки: именно они реально играют без интернета. Онлайн — список лайков с
 * сервера, он шире, если автозагрузка любимого выключена.
 */
fun favoritesForDisplay(
    starred: List<Song>?,
    downloads: List<Song>,
    offline: Boolean,
): List<Song> = if (offline || starred == null) downloads else starred
