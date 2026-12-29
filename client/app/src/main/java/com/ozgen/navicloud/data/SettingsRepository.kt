package com.ozgen.navicloud.data

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import javax.inject.Inject
import javax.inject.Singleton

private val KEY_STREAM_QUALITY = stringPreferencesKey("stream_quality")
private val KEY_STREAM_PROXY_FALLBACK = booleanPreferencesKey("stream_proxy_fallback")
private val KEY_OFFLINE_MODE = booleanPreferencesKey("offline_mode")
private val KEY_STREAM_CACHE_MAX_MB = intPreferencesKey("stream_cache_max_mb")
private val KEY_DOWNLOAD_WIFI_ONLY = booleanPreferencesKey("download_wifi_only")
private val KEY_DOWNLOAD_LIKED = booleanPreferencesKey("download_liked_tracks")
private val KEY_PREFETCH_ENABLED = booleanPreferencesKey("prefetch_enabled")
private val KEY_PREFETCH_WIFI_ONLY = booleanPreferencesKey("prefetch_wifi_only")
private val KEY_INTERNET_LYRICS = booleanPreferencesKey("internet_lyrics")
private val KEY_WAVE_DJ = booleanPreferencesKey("wave_dj")
private val KEY_TRACK_GENRES_WAVE = booleanPreferencesKey("track_genres_wave")
private val KEY_RC_DEVICE_ID = stringPreferencesKey("rc_device_id")
private val KEY_RC_DEVICE_NAME = stringPreferencesKey("rc_device_name")
private val KEY_RC_SECRET = stringPreferencesKey("rc_secret")
private val KEY_LANGUAGE = stringPreferencesKey("app_language")
private val KEY_WELCOME_SEEN = booleanPreferencesKey("welcome_seen")
private val KEY_ACCENT_COLOR = stringPreferencesKey("appearance_accent_color")
private val KEY_PREFER_PITCH_BLACK = booleanPreferencesKey("appearance_prefer_pitch_black")
private val KEY_ALBUM_ART_GLOW = booleanPreferencesKey("appearance_album_art_glow")

@Singleton
class SettingsRepository @Inject constructor(
    @ApplicationContext private val context: Context,
    private val dataStore: DataStore<Preferences>,
) : OfflineModeSource, LyricsSettings, WaveGenresSettings {
    /** Свой scope: флаг нужен синхронно (StateFlow), а не только внутри Compose. */
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    val streamQuality: Flow<StreamQuality> = dataStore.data.map { prefs ->
        prefs[KEY_STREAM_QUALITY]?.let { runCatching { StreamQuality.valueOf(it) }.getOrNull() }
            ?: StreamQuality.RAW
    }

    suspend fun setStreamQuality(quality: StreamQuality) {
        dataStore.edit { it[KEY_STREAM_QUALITY] = quality.name }
    }

    /**
     * Прямой CDN не сыграл хотя бы раз — дальше просим сервер проксировать
     * `/rest/stream` (`proxy=1`), чтобы не ждать таймаут на каждом треке.
     */
    val streamProxyFallback: Flow<Boolean> =
        dataStore.data.map { it[KEY_STREAM_PROXY_FALLBACK] ?: false }

    suspend fun setStreamProxyFallback(enabled: Boolean) {
        dataStore.edit { it[KEY_STREAM_PROXY_FALLBACK] = enabled }
    }

    /**
     * Ручной тумблер «Офлайн-режим» ИЛИ реальная потеря сети. Без второго
     * условия при пропаже интернета плеер ставил HTTP-URL нескачанных лайков
     * и ловил ошибки вместо того, чтобы сразу играть локальные загрузки.
     */
    override val offlineMode: Flow<Boolean> =
        combine(manualOfflineFlow(), onlineFlow()) { manual, online -> manual || !online }
            .distinctUntilChanged()

    private fun manualOfflineFlow(): Flow<Boolean> =
        dataStore.data.map { it[KEY_OFFLINE_MODE] ?: false }

    private fun onlineFlow(): Flow<Boolean> = callbackFlow {
        val cm = context.getSystemService(ConnectivityManager::class.java)
        if (cm == null) {
            trySend(true)
            awaitClose { }
            return@callbackFlow
        }
        fun currentOnline(): Boolean {
            val network = cm.activeNetwork ?: return false
            val caps = cm.getNetworkCapabilities(network) ?: return false
            return caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
        }
        trySend(currentOnline())
        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                trySend(currentOnline())
            }

            override fun onLost(network: Network) {
                trySend(currentOnline())
            }

            override fun onCapabilitiesChanged(
                network: Network,
                networkCapabilities: NetworkCapabilities,
            ) {
                trySend(currentOnline())
            }
        }
        cm.registerDefaultNetworkCallback(callback)
        awaitClose { runCatching { cm.unregisterNetworkCallback(callback) } }
    }.distinctUntilChanged()

    suspend fun setOfflineMode(enabled: Boolean) {
        dataStore.edit { it[KEY_OFFLINE_MODE] = enabled }
    }

    /** Akış cache'i üst sınırı (MB). */
    val streamCacheMaxMb: Flow<Int> = dataStore.data.map { it[KEY_STREAM_CACHE_MAX_MB] ?: 512 }

    suspend fun setStreamCacheMaxMb(mb: Int) {
        dataStore.edit { it[KEY_STREAM_CACHE_MAX_MB] = mb }
    }

    /** Kalıcı indirmeler yalnızca WiFi'de (metered ağda kuyruk bekler). */
    val downloadWifiOnly: Flow<Boolean> = dataStore.data.map { it[KEY_DOWNLOAD_WIFI_ONLY] ?: true }

    suspend fun setDownloadWifiOnly(enabled: Boolean) {
        dataStore.edit { it[KEY_DOWNLOAD_WIFI_ONLY] = enabled }
    }

    /**
     * «Скачивать лайкнутые треки» — по умолчанию ВЫКЛ: лайк живёт на сервере, а
     * устройство наполняется только если человек сам попросил. Уже скачанное при
     * обновлении не стирается: стирание — отдельное действие в настройках.
     */
    val downloadLiked: StateFlow<Boolean> = dataStore.data
        .map { it[KEY_DOWNLOAD_LIKED] ?: false }
        .stateIn(scope, SharingStarted.Eagerly, false)

    suspend fun setDownloadLiked(enabled: Boolean) {
        dataStore.edit { it[KEY_DOWNLOAD_LIKED] = enabled }
    }

    /** Sıradaki şarkıların ilk kısmını önden akış cache'ine ısıt. */
    val prefetchEnabled: Flow<Boolean> = dataStore.data.map { it[KEY_PREFETCH_ENABLED] ?: true }

    suspend fun setPrefetchEnabled(enabled: Boolean) {
        dataStore.edit { it[KEY_PREFETCH_ENABLED] = enabled }
    }

    val prefetchWifiOnly: Flow<Boolean> = dataStore.data.map { it[KEY_PREFETCH_WIFI_ONLY] ?: true }

    suspend fun setPrefetchWifiOnly(enabled: Boolean) {
        dataStore.edit { it[KEY_PREFETCH_WIFI_ONLY] = enabled }
    }

    /** Sunucuda söz yoksa LRCLIB'ten internet fallback (varsayılan açık). */
    override val internetLyricsEnabled: Flow<Boolean> =
        dataStore.data.map { it[KEY_INTERNET_LYRICS] ?: true }

    suspend fun setInternetLyrics(enabled: Boolean) {
        dataStore.edit { it[KEY_INTERNET_LYRICS] = enabled }
    }

    val waveDj = dataStore.data.map { it[KEY_WAVE_DJ] ?: false }
        .stateIn(scope, SharingStarted.Eagerly, false)

    suspend fun setWaveDj(enabled: Boolean) {
        dataStore.edit { it[KEY_WAVE_DJ] = enabled }
    }

    /** Пилот per-track жанров в персональной волне; дефолт — включён. */
    override val trackGenresEnabled: Flow<Boolean> =
        dataStore.data.map { it[KEY_TRACK_GENRES_WAVE] ?: true }

    suspend fun setTrackGenresEnabled(enabled: Boolean) {
        dataStore.edit { it[KEY_TRACK_GENRES_WAVE] = enabled }
    }

    // --- Uzaktan kumanda kimliği (RC-1/RC-2) ---

    /** Kalıcı cihaz kimliği — ilk çağrıda üretilip saklanır (handshake + mDNS dedup). */
    suspend fun rcDeviceId(): String {
        var id: String? = null
        dataStore.edit { prefs ->
            id = prefs[KEY_RC_DEVICE_ID] ?: java.util.UUID.randomUUID().toString().also {
                prefs[KEY_RC_DEVICE_ID] = it
            }
        }
        return id!!
    }

    /** Cihaz seçicide görünen ad — otomatik default (model), ayardan düzenlenebilir. */
    val rcDeviceName: Flow<String> = dataStore.data.map { prefs ->
        prefs[KEY_RC_DEVICE_NAME]?.takeIf { it.isNotBlank() }
            ?: "NaviCloud • ${android.os.Build.MODEL}"
    }

    suspend fun setRcDeviceName(name: String) {
        dataStore.edit { prefs ->
            val v = name.trim()
            if (v.isBlank()) prefs.remove(KEY_RC_DEVICE_NAME) else prefs[KEY_RC_DEVICE_NAME] = v
        }
    }

    /** Sabit uzaktan kumanda parolası (RC-7); boş = PIN modu. */
    val rcSecret: Flow<String> = dataStore.data.map { it[KEY_RC_SECRET].orEmpty() }

    suspend fun setRcSecret(secret: String) {
        dataStore.edit { prefs ->
            val v = secret.trim()
            if (v.isBlank()) prefs.remove(KEY_RC_SECRET) else prefs[KEY_RC_SECRET] = v
        }
    }

    /** Uygulama dili; varsayılan sistem dili (SYSTEM). */
    val language: Flow<com.ozgen.navicloud.i18n.AppLanguage> =
        dataStore.data.map { com.ozgen.navicloud.i18n.appLanguageOf(it[KEY_LANGUAGE]) }

    /** Приветствие пустой библиотеки уже показывали и закрывали. */
    val welcomeSeen: StateFlow<Boolean> = dataStore.data
        .map { it[KEY_WELCOME_SEEN] ?: false }
        .stateIn(scope, SharingStarted.Eagerly, false)

    suspend fun setWelcomeSeen() {
        dataStore.edit { it[KEY_WELCOME_SEEN] = true }
    }

    suspend fun setLanguage(language: com.ozgen.navicloud.i18n.AppLanguage) {
        dataStore.edit { it[KEY_LANGUAGE] = language.name }
    }

    // --- Görünüm (Android/Desktop ortak sözleşmesi) ---

    val accentColor: Flow<AccentColor> = dataStore.data.map { prefs ->
        prefs[KEY_ACCENT_COLOR]?.let { runCatching { AccentColor.valueOf(it) }.getOrNull() }
            ?: AccentColor.AUTO
    }

    val preferPitchBlack: Flow<Boolean> =
        dataStore.data.map { it[KEY_PREFER_PITCH_BLACK] ?: false }

    val albumArtGlow: Flow<Boolean> =
        dataStore.data.map { it[KEY_ALBUM_ART_GLOW] ?: true }

    val appearance: Flow<AppearancePreferences> =
        combine(accentColor, preferPitchBlack, albumArtGlow) { accent, black, glow ->
            AppearancePreferences(accent, black, glow)
        }

    suspend fun setAccentColor(accent: AccentColor) {
        dataStore.edit { it[KEY_ACCENT_COLOR] = accent.name }
    }

    suspend fun setPreferPitchBlack(enabled: Boolean) {
        dataStore.edit { it[KEY_PREFER_PITCH_BLACK] = enabled }
    }

    suspend fun setAlbumArtGlow(enabled: Boolean) {
        dataStore.edit { it[KEY_ALBUM_ART_GLOW] = enabled }
    }
}
