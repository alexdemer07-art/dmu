package com.ozgen.navicloud.playback

import com.ozgen.navicloud.audio.EMPTY_SLEEP_TIMER
import com.ozgen.navicloud.audio.SleepTimerPreset
import com.ozgen.navicloud.audio.SleepTimerState
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.StreamQuality
import kotlinx.coroutines.flow.StateFlow
import kotlinx.serialization.Serializable

/**
 * Platform-bağımsız çalma API'si. UI yalnızca bu dosyadaki tiplerle konuşur —
 * Media3 (ya da ileride masaüstünde vlcj) tipleri UI'a SIZMAZ. KMP'ye
 * geçişte bu dosya ortak modüle taşınır, her platform kendi
 * implementasyonunu bind eder (Android: [Media3PlayerController]).
 */
/**
 * What started playback — drives endless continuation when the queue runs out.
 * `@Serializable` (polimorfik): uzaktan kumandada SET_QUEUE ile aktarılır → alıcı endless'ı sürdürür (RC-0).
 */
@Serializable
sealed interface PlaybackContext {
    @Serializable data class Album(val albumId: String, val artistId: String?) : PlaybackContext
    @Serializable data class Artist(val artistId: String) : PlaybackContext
    @Serializable data class Playlist(val playlistId: String) : PlaybackContext
    @Serializable data object AllSongs : PlaybackContext
    @Serializable data class Genre(val genre: String) : PlaybackContext
    /** «Любимое»: endless-дозаправка продолжает и зацикливает только избранное. */
    @Serializable data object Favorites : PlaybackContext
    /**
     * DMU wave: endless radio. `seedArtistId` — явное радио артиста, `seedTrackId` —
     * «Волна по треку»; оба пустые — персональная волна. Контекст сохраняется на
     * всё время сессии: дозаправка никогда не подменяет сид играющим артистом.
     */
    @Serializable data class Wave(
        val seedArtistId: String? = null,
        val seedTrackId: String? = null,
        /** Тематическая станция («work» — «Музыка для работы»): бесконечная, без семян. */
        val station: String? = null,
        /** Явная волна по зонтику жанра из словаря Demer. */
        val genre: String? = null,
        /** Явная волна по листу-поджанру из словаря Demer. */
        val subgenre: String? = null,
    ) : PlaybackContext

    /** Подкаст: очередь — все выпуски шоу, автопереход заворачивает по кругу. */
    @Serializable data class Podcast(val showId: String) : PlaybackContext
}

/** Дефолтные потоки для фейков/платформ, которым скорость и ошибка подкастов не нужны. */
val DEFAULT_PLAYBACK_SPEED: StateFlow<Float> = kotlinx.coroutines.flow.MutableStateFlow(1.0f)
val NO_PLAYBACK_ERROR: StateFlow<String?> = kotlinx.coroutines.flow.MutableStateFlow(null)

enum class RepeatMode { OFF, ALL, ONE }

/**
 * Kuyruktaki bir girdi. Aynı şarkı kuyruğa iki kez eklenebilir; [uid] her
 * girdiye özeldir ve satır kimliği/reorder/swipe işlemlerinde TEK doğru
 * referanstır (indeksler bayatlayabilir, uid bayatlamaz).
 */
data class QueueTrack(
    val uid: String,
    val song: Song,
    /** Çözülmüş kapak URL'i (Android'de auth'lu Subsonic URL'i). */
    val artworkUrl: String?,
)

data class PlayerUiState(
    val currentTrack: QueueTrack? = null,
    val isPlaying: Boolean = false,
    val isBuffering: Boolean = false,
    val shuffle: Boolean = false,
    val repeat: RepeatMode = RepeatMode.OFF,
    val queue: List<QueueTrack> = emptyList(),
    val currentIndex: Int = 0,
)

interface PlayerController {
    val state: StateFlow<PlayerUiState>

    /** Kuyruk başlığındaki "Şuradan çalınıyor: X" etiketi. */
    val contextLabel: StateFlow<String?>

    /** Şu an çalan bağlam — koleksiyon sayfaları play butonunu pause'a çevirir. */
    val currentContext: StateFlow<PlaybackContext?>

    /** Endless/otomatik oynatma anahtarı. */
    val endless: StateFlow<Boolean>

    /** Bildirimden "player'ı aç" istekleri (sayaç artar, UI sheet'i açar). */
    val expandRequests: StateFlow<Int>

    /** Aktif akış kalitesi (codec rozetindeki transcode göstergesi için). */
    val streamQuality: StateFlow<StreamQuality>

    val positionMs: Long
    val durationMs: Long

    /** Скорость подкаста (0.5–2.0); музыка всегда 1.0, при запуске приложения 1.0. */
    val playbackSpeed: StateFlow<Float> get() = DEFAULT_PLAYBACK_SPEED
    fun setSpeed(speed: Float) {}

    /** Ошибка подкаста (прямой поток и прокси не заиграли) — для кнопки «Повторить». */
    val playbackError: StateFlow<String?> get() = NO_PLAYBACK_ERROR
    fun retryFailedPlayback() {}

    fun play(
        songs: List<Song>,
        startIndex: Int = 0,
        context: PlaybackContext? = null,
        contextLabel: String? = null,
        /** Başlangıç parçasında başlanacak konum (ms) — cihazlar arası "kaldığın yerden" için. */
        startPositionMs: Long = 0L,
    )

    /** Şarkıların KOPYASINI çalanın hemen arkasına ekler (taşıma değil). */
    fun playNext(songs: List<Song>)
    fun addToQueue(songs: List<Song>)

    fun togglePlayPause()
    fun seekTo(positionMs: Long)
    fun skipNext()
    fun skipPrevious()
    fun seekToQueueItem(index: Int)

    // UID tabanlı kuyruk işlemleri — UI closure'ları bayat indeks dondurabilir,
    // uid her zaman çağrı anında çözülür
    fun seekToUid(uid: String)
    fun removeQueueItemByUid(uid: String)
    fun moveQueueItemUidTo(uid: String, target: Int)

    /** Girdiyi çalanın hemen arkasına TAŞIR (kuyruk içi işlem). */
    fun playNextByUid(uid: String)

    /**
     * Дизлайк: убрать из очереди все копии трека [songId], почистить буфер волны
     * и, если удалена текущая позиция, перейти к следующему треку (или добора
     * волны, если очередь опустела). Воспроизведение не текущего трека не меняется.
     */
    fun excludeSong(songId: String)

    fun toggleShuffle()

    /** Идемпотентно включает/выключает shuffle (для «Перемешать» радио артиста). */
    fun setShuffle(enabled: Boolean) {
        if (state.value.shuffle != enabled) toggleShuffle()
    }

    fun cycleRepeat()
    fun toggleEndless()

    /** Çalmayı durdurur, kuyruğu ve kalıcı kuyruğu temizler, player UI kapanır. */
    fun stop()

    fun requestExpand()

    // --- Uyku zamanlayıcı (saf app mantığı; platforma göre override) ---
    // Default'lar no-op: masaüstü kendi pass'inde doldurana dek derlenmeye devam eder.
    val sleepTimer: StateFlow<SleepTimerState> get() = EMPTY_SLEEP_TIMER
    fun startSleepTimer(preset: SleepTimerPreset) {}
    fun cancelSleepTimer() {}
}
