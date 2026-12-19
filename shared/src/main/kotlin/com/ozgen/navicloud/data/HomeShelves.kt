package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.HomeShelf
import com.ozgen.navicloud.i18n.Strings

/**
 * Заголовок полки Главной: известные ключи локализуются на клиенте,
 * неизвестные (новая полка со старого/нового сервера) — серверный `title`.
 */
fun homeShelfTitle(shelf: HomeShelf, strings: Strings): String = when (shelf.key) {
    "new_releases" -> strings.homeNewReleasesTitle
    "chart:world" -> strings.homeChartWorld
    "chart:russia" -> strings.homeChartRussia
    else -> when (shelf.genre) {
        "Pop" -> strings.homeGenrePop
        "Electronic" -> strings.homeGenreElectronic
        "Hip-Hop & R&B" -> strings.homeGenreHipHopRnb
        "Rock & Alternative" -> strings.homeGenreRockAlt
        "Afro & Latin" -> strings.homeGenreAfroLatin
        "Jazz & Classical" -> strings.homeGenreJazzClassical
        "Chanson" -> strings.homeGenreChanson
        "Folk & Acoustic" -> strings.homeGenreFolkAcoustic
        "Blues" -> strings.homeGenreBlues
        else -> shelf.title
    }
}
