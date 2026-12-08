package com.ozgen.navicloud

/** Uygulama künyesi — "Hakkında" ekranında gösterilir. */
object AppInfo {
    const val NAME = "DMU"
    const val VERSION = GENERATED_APP_VERSION
    const val LICENSE = "GPLv3"
    const val REPO_URL = "https://github.com/akinozgen/navicloud"

    /**
     * Сервер по умолчанию: на экране входа спрашиваем только логин и пароль.
     * Русский DMU — про свой сервер, поэтому адрес живёт в коде, а не в поле
     * формы; другой сервер добавляется в настройках (и через «Другой сервер»).
     */
    const val DEFAULT_SERVER_URL = "https://music.demerdxbx.ru"

    /**
     * Числовой код версии десктопа для авто-обновления, вычисляется из [VERSION]:
     * «0.1.9» → 0*1_000_000 + 1*1_000 + 9 = 1009. Растёт вместе с версией —
     * отдельно поднимать не нужно.
     */
    val DESKTOP_VERSION_CODE: Int = run {
        val parts = VERSION.substringBefore('-').split('.').map { it.toIntOrNull() ?: 0 }
        parts.getOrElse(0) { 0 } * 1_000_000 + parts.getOrElse(1) { 0 } * 1_000 + parts.getOrElse(2) { 0 }
    }
}
