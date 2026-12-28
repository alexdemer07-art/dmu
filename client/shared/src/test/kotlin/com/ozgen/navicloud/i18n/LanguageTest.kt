package com.ozgen.navicloud.i18n

import kotlin.test.Test
import kotlin.test.assertEquals

class LanguageTest {
    @Test
    fun `missing saved language falls back to system locale`() {
        assertEquals(AppLanguage.SYSTEM, appLanguageOf(null))
        assertEquals(AppLanguage.SYSTEM, appLanguageOf(""))
        assertEquals(AppLanguage.SYSTEM, appLanguageOf("garbage"))
        assertEquals(AppLanguage.RUSSIAN, appLanguageOf("RUSSIAN"))
    }
}
