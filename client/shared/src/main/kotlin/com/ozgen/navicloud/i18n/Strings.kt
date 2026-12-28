package com.ozgen.navicloud.i18n

import java.util.Locale

// NOT: `interface Strings` + `EnStrings` + `TrStrings` artık ELLE yazılmaz —
// src/main/i18n/{keys,en,tr}.json'dan `genI18n` Gradle task'ı GeneratedStrings.kt
// olarak üretir. Yeni metin = JSON düzenle. Burada yalnız dil seçimi mantığı kalır.

/**
 * Uygulama dili. SYSTEM → JVM varsayılan locale'ine göre TR/DE/EN çözülür.
 * Ayarlardan elle TURKISH/ENGLISH/GERMAN seçilebilir.
 */
enum class AppLanguage { SYSTEM, TURKISH, ENGLISH, GERMAN, RUSSIAN }

/** SYSTEM'i somut dile indirger (locale dili tr→TR, de→DE, ru→RU, aksi EN). */
fun AppLanguage.resolved(): AppLanguage = when (this) {
    AppLanguage.SYSTEM -> when (Locale.getDefault().language) {
        "tr" -> AppLanguage.TURKISH
        "de" -> AppLanguage.GERMAN
        "ru" -> AppLanguage.RUSSIAN
        else -> AppLanguage.ENGLISH
    }
    else -> this
}

fun stringsFor(language: AppLanguage): Strings = when (language.resolved()) {
    AppLanguage.TURKISH -> TrStrings
    AppLanguage.GERMAN -> DeStrings
    AppLanguage.RUSSIAN -> RuStrings
    else -> EnStrings
}

// Kayıtlı tercih yoksa sistem dili (SYSTEM): Rusça Windows/telefon Rusça açar,
// geri kalan diller resolved() içinde İngilizceye düşer.
fun appLanguageOf(name: String?): AppLanguage =
    runCatching { AppLanguage.valueOf(name ?: "") }.getOrDefault(AppLanguage.SYSTEM)

/**
 * Compose dışı (toast, tepsi menüsü, pencere) kod için dil erişim noktası.
 * Compose tarafı LocalStrings kullanır. Uygulama açılışında/ayar değişince güncellenir.
 */
object I18n {
    @Volatile
    var language: AppLanguage = AppLanguage.ENGLISH
    val strings: Strings get() = stringsFor(language)
}
