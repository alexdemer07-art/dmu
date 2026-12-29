package com.ozgen.navicloud.playback

import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.DownloadsPort
import com.ozgen.navicloud.data.MusicRepository
import com.ozgen.navicloud.data.OfflineModeSource
import kotlinx.coroutines.flow.first
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/**
 * Player implementasyonlarının (Media3/Android, mpv/masaüstü) paylaştığı
 * kuyruk mantığı: endless devam stratejileri, kuyruk kalıcılığı, offline
 * filtresi ve scrobble kuralı. Player'a dokunmaz — saf karar/veri katmanı.
 */

// Kalıcı kuyruk şeması: Android'in mevcut DataStore kaydıyla birebir aynı
// alan adları — geçiş sonrası eski kayıt okunmaya devam eder.
@Serializable
data class PersistedTrack(
    val id: String,
    val title: String,
    val artist: String? = null,
    val album: String? = null,
    val albumId: String? = null,
    val artistId: String? = null,
    val coverArt: String? = null,
    val duration: Int = 0,
    val suffix: String? = null,
    val bitRate: Int? = null,
    val samplingRate: Int? = null,
    val starred: Boolean = false,
)

@Serializable
data class PersistedQueueState(
    val tracks: List<PersistedTrack>,
    val index: Int,
    val positionMs: Long,
    val contextLabel: String? = null,
    /** Контекст воспроизведения: без него после рестарта Favorites становился null → randomSongs. */
    val context: PlaybackContext? = null,
    val endless: Boolean = false,
    val shuffle: Boolean = false,
)

/** Kalıcı kuyruğun ham JSON deposu: Android DataStore, masaüstü dosya. */
interface QueueStateStore {
    suspend fun save(json: String)
    suspend fun load(): String?
    suspend fun clear()
}

/**
 * «Любимое»: следующие избранные треки, которых ещё нет в очереди; когда все
 * избранные уже в очереди — начинаем список заново с верха (цикл по библиотеке,
 * без ухода в случайный каталог).
 */
fun favoritesContinuation(
    favorites: List<Song>,
    excludeIds: Collection<String>,
    chunk: Int,
): List<Song> {
    if (chunk <= 0 || favorites.isEmpty()) return emptyList()
    val unique = favorites.distinctBy { it.id }
    val exclude = excludeIds.toSet()
    val fresh = unique.filter { it.id !in exclude }
    return (if (fresh.isNotEmpty()) fresh else unique).take(chunk)
}

/**
 * Navidrome scrobble kuralı: doğal bitiş HER ZAMAN submission; erken
 * geçişte sürenin yarısı ya da 4 dakika (hangisi önce) çalındıysa submission.
 */
fun shouldSubmitScrobble(durationSec: Int, playedMs: Long, naturalEnd: Boolean): Boolean =
    naturalEnd || (durationSec > 0 && playedMs >= minOf(durationSec * 500L, 240_000L))

class QueueCore(
    private val music: MusicRepository,
    private val downloads: DownloadsPort,
    private val offline: OfflineModeSource,
    private val store: QueueStateStore,
    private val json: Json,
) : PlaybackQueue {
    override suspend fun isOffline(): Boolean = offline.offlineMode.first()

    /**
     * Pre-resolves the tracks the listener will hear next (server `/rest/warm`).
     * A cold source lookup costs 4-13 s of silence between tracks; from cache it is ~10 ms.
     */
    override suspend fun warm(ids: List<String>) {
        if (ids.isEmpty()) return
        runCatching { music.warm(ids, upcoming = true) }
    }

    /**
     * Offline modda yalnız indirilenler çalınır. Boş dönerse çağıran
     * kullanıcıya söyler (platform bildirimi player tarafında).
     */
    override suspend fun filterForOffline(songs: List<Song>): List<Song> {
        if (!isOffline()) return songs
        val ids = downloads.downloadedIds.first().toSet()
        return songs.filter { it.id in ids }
    }

    /**
     * Endless devamı: bağlama göre yeni şarkılar. Offline'da ASLA sunucuya
     * gitmez; sadece indirilenlerden besler (tükenince boş döner → durur).
     */
    override suspend fun fetchContinuation(
        context: PlaybackContext?,
        chunk: Int,
        excludeIds: Collection<String>,
    ): List<Song> =
        runCatching {
            if (isOffline()) {
                val downloaded = downloads.allDownloadedSongs().shuffled()
                return@runCatching if (context is PlaybackContext.Favorites) {
                    // Офлайн-«Любимое»: если список лайков есть в кэше, играем
                    // только скачанные лайки, а не посторонние загрузки.
                    val liked = runCatching { music.starred().songs.map { it.id }.toSet() }.getOrNull()
                    if (liked != null) downloaded.filter { it.id in liked } else downloaded
                } else {
                    downloaded
                }
            }
            suspend fun likedContinuation(): List<Song> =
                favoritesContinuation(music.starred().songs, excludeIds, chunk)
            when (context) {
                is PlaybackContext.Album -> {
                    // Ана sanatçının başka bir albümüyle devam
                    val artistId = context.artistId
                    if (artistId != null) {
                        val albums = music.artist(artistId).albums.shuffled()
                        albums.firstOrNull { it.id != context.albumId }?.let { album ->
                            music.album(album.id).songs
                        } ?: likedContinuation()
                    } else {
                        likedContinuation()
                    }
                }
                is PlaybackContext.Artist ->
                    music.similarSongs(context.artistId, chunk)
                        .ifEmpty { likedContinuation() }
                // DMU wave: always a fresh chunk of the SAME context (personal /
                // artist radio / wave by track), never reseeded by the playing artist.
                is PlaybackContext.Wave ->
                    music.waveChunk(
                        count = chunk,
                        seedArtistId = context.seedArtistId,
                        seedTrackId = context.seedTrackId,
                        station = context.station,
                        genre = context.genre,
                        subgenre = context.subgenre,
                        excludeIds = excludeIds,
                    ).songs
                PlaybackContext.Favorites ->
                    likedContinuation()
                is PlaybackContext.Podcast -> emptyList()
                is PlaybackContext.Playlist -> {
                    val songs = music.playlist(context.playlistId).songs
                    favoritesContinuation(songs, excludeIds, chunk)
                }
                is PlaybackContext.Genre,
                PlaybackContext.AllSongs,
                null,
                -> likedContinuation()
            }
        }.getOrDefault(emptyList())

    // ---- Kuyruk kalıcılığı ----

    override suspend fun persist(
        songs: List<Song>,
        index: Int,
        positionMs: Long,
        contextLabel: String?,
        context: PlaybackContext?,
        endless: Boolean,
        shuffle: Boolean,
    ) {
        runCatching {
            val payload = PersistedQueueState(
                tracks = songs.map { s ->
                    PersistedTrack(
                        id = s.id, title = s.title, artist = s.artist, album = s.album,
                        albumId = s.albumId, artistId = s.artistId, coverArt = s.coverArt,
                        duration = s.duration, suffix = s.suffix, bitRate = s.bitRate,
                        samplingRate = s.samplingRate, starred = s.starred,
                    )
                },
                index = index,
                positionMs = positionMs,
                contextLabel = contextLabel,
                context = context,
                endless = endless,
                shuffle = shuffle,
            )
            store.save(json.encodeToString(PersistedQueueState.serializer(), payload))
        }
    }

    data class RestoredQueue(
        val songs: List<Song>,
        val index: Int,
        val positionMs: Long,
        val contextLabel: String?,
        val context: PlaybackContext? = null,
        val endless: Boolean = false,
        val shuffle: Boolean = false,
    )

    override suspend fun restore(): RestoredQueue? = runCatching {
        val encoded = store.load() ?: return null
        val saved = json.decodeFromString(PersistedQueueState.serializer(), encoded)
        if (saved.tracks.isEmpty()) return null
        val restored = RestoredQueue(
            songs = saved.tracks.map { t ->
                Song(
                    id = t.id, title = t.title, album = t.album, albumId = t.albumId,
                    artist = t.artist, artistId = t.artistId, coverArt = t.coverArt,
                    duration = t.duration, track = null, discNumber = null, year = null,
                    bitRate = t.bitRate, suffix = t.suffix, contentType = null,
                    size = null, starred = t.starred, samplingRate = t.samplingRate,
                )
            },
            index = saved.index,
            positionMs = saved.positionMs,
            contextLabel = saved.contextLabel,
            context = saved.context,
            endless = saved.endless,
            shuffle = saved.shuffle,
        )
        val filtered = filterRestoredQueue(restored, music.dislikedIds())
        if (filtered == null) {
            runCatching { store.clear() }
            return null
        }
        filtered
    }.getOrNull()

    override suspend fun clearPersisted() {
        runCatching { store.clear() }
    }
}
