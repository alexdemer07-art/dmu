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

    /** Числовой код версии десктопа для авто-обновления; поднимать при релизе. */
    const val DESKTOP_VERSION_CODE = 28
}
