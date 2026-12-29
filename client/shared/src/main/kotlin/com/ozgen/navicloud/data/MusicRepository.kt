package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.Album
import com.ozgen.navicloud.core.model.Artist
import com.ozgen.navicloud.core.model.HomeShelf
import com.ozgen.navicloud.core.model.HomeSectionType
import com.ozgen.navicloud.core.model.ListeningStats
import com.ozgen.navicloud.core.model.Lyrics
import com.ozgen.navicloud.core.model.LyricsLine
import com.ozgen.navicloud.core.model.Playlist
import com.ozgen.navicloud.core.model.PodcastContinue
import com.ozgen.navicloud.core.model.PodcastEpisode
import com.ozgen.navicloud.core.model.PodcastFavorites
import com.ozgen.navicloud.core.model.PodcastHome
import com.ozgen.navicloud.core.model.PodcastProgressResult
import com.ozgen.navicloud.core.model.PodcastShelf
import com.ozgen.navicloud.core.model.PodcastShow
import com.ozgen.navicloud.core.model.PodcastShowDetail
import com.ozgen.navicloud.core.model.SearchResult
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.core.model.StatsPeriod
import com.ozgen.navicloud.core.model.Wave
import com.ozgen.navicloud.core.model.WaveSeed
import com.ozgen.navicloud.core.network.dto.AlbumDto
import com.ozgen.navicloud.core.network.dto.ArtistDto
import com.ozgen.navicloud.core.network.dto.PlaylistDto
import com.ozgen.navicloud.core.network.dto.PodcastEpisodeDto
import com.ozgen.navicloud.core.network.dto.PodcastProgressRequest
import com.ozgen.navicloud.core.network.dto.PodcastShowDto
import com.ozgen.navicloud.core.network.dto.PodcastFavoriteRequest
import com.ozgen.navicloud.core.network.dto.SongDto
import com.ozgen.navicloud.core.network.dto.WaveSeedDto
import com.ozgen.navicloud.core.network.ListenRequest
import com.ozgen.navicloud.core.network.SubsonicException
import com.ozgen.navicloud.core.network.unwrap
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import javax.inject.Inject
import javax.inject.Singleton

private fun AlbumDto.toModel() = Album(
    id = id,
    name = name ?: album ?: title ?: "",
    artist = artist ?: "",
    artistId = artistId,
    coverArt = coverArt,
    songCount = songCount,
    duration = duration,
    year = year,
    genre = genre,
    starred = starred != null,
)

private fun SongDto.toModel() = Song(
    id = id,
    title = title,
    album = album,
    albumId = albumId,
    artist = artist,
    artistId = artistId,
    coverArt = coverArt,
    duration = duration,
    track = track,
    discNumber = discNumber,
    year = year,
    bitRate = bitRate,
    suffix = suffix,
    contentType = contentType,
    size = size,
    starred = starred != null,
    samplingRate = samplingRate,
    channelCount = channelCount,
    bitDepth = bitDepth,
)

private fun ArtistDto.toModel() = Artist(
    id = id,
    name = name,
    coverArt = coverArt,
    artistImageUrl = artistImageUrl,
    albumCount = albumCount,
    starred = starred != null,
)

/**
 * Объяснение волны необязательно: старый сервер поле `seed` не отдаёт вовсе,
 * а новый может отдать пустыми метками. Оба случая значат «строку не рисуем».
 */
internal fun WaveSeedDto.toModel() = WaveSeed(mode = mode, tags = tags)

private fun PlaylistDto.toModel(currentUser: String?) = Playlist(
    id = id,
    name = name,
    comment = comment,
    songCount = songCount,
    duration = duration,
    coverArt = coverArt,
    owner = owner,
    isPublic = isPublic,
    readonly = readonly,
    changed = changed,
    // Senaryo A: readonly birincil sinyal; yoksa owner fallback; o da yoksa
    // varsayılan true (Senaryo B: ilk mutasyondaki error 50 oturum katmanında yakalanır)
    editable = when {
        readonly != null -> !readonly
        owner != null && currentUser != null -> owner.equals(currentUser, ignoreCase = true)
        else -> true
    },
)

@Serializable
data class AlbumDetail(val album: Album, val songs: List<Song>)
@Serializable
data class ArtistDetail(
    val artist: Artist,
    val albums: List<Album>,
    val biography: String?,
    val similar: List<Artist>,
    /** Real artist photo URL if the server has one; placeholders filtered out. */
    val imageUrl: String? = null,
)

/** Полный экран артиста: дискография + топ одним ответом `/api/artist`. */
data class ArtistPageData(val detail: ArtistDetail, val top: List<Song>)

// Last.fm's well-known star placeholder — Navidrome serves it when no agent is configured
private const val LASTFM_PLACEHOLDER_HASH = "2a96cbd8b46e442fc41c2b86b821562f"

private fun String?.realImageUrlOrNull(): String? =
    this?.takeIf { it.isNotBlank() && !it.contains(LASTFM_PLACEHOLDER_HASH) }
@Serializable
data class PlaylistDetail(val playlist: Playlist, val songs: List<Song>)

/** Sunucu error 50: liste bu kullanıcı için yazılamaz (smart liste / sahibi değil). */
class PlaylistReadOnlyException(val playlistId: String) : Exception("Playlist salt okunur: $playlistId")

/** Yerel görünüm sunucudan sapmış (index doğrulaması tutmadı) — force-refresh gerekir. */
class PlaylistStaleException(val playlistId: String) : Exception("Playlist bayat: $playlistId")

/** Размер одного куска волны на сервере/клиенте (серверный максимум — 50). */
const val WAVE_CHUNK_SIZE = 50
/** Сервер режет `exclude` по последним 200 id; клиент делает то же до отправки. */
const val WAVE_EXCLUDE_LIMIT = 200

/**
 * Собирает query-параметр `exclude`: чистит пустые, убирает дубли, оставляет
 * хвост (последние добавленные в очередь важнее старых сыгранных).
 */
internal fun formatWaveExclude(
    ids: Collection<String>,
    limit: Int = WAVE_EXCLUDE_LIMIT,
): String? {
    val cleaned = ids.asSequence()
        .map { it.trim() }
        .filter { it.isNotEmpty() }
        .distinct()
        .toList()
    if (cleaned.isEmpty()) return null
    return cleaned.takeLast(limit.coerceAtLeast(1)).joinToString(",")
}

// TTL'ler: entity ne kadar oynaksa o kadar kısa
private const val TTL_HOME = 30L * 60 * 1000
private const val TTL_LISTS = 6L * 60 * 60 * 1000
private const val TTL_STABLE = 24L * 60 * 60 * 1000
/**
 * Списки библиотеки (артисты, все треки): меняются редко, но не «навсегда» —
 * исправление на сервере должно доезжать в тот же день, а не через сутки.
 */
private const val TTL_LIBRARY = 2L * 60 * 60 * 1000
private const val TTL_SEARCH = 15L * 60 * 1000
private const val TTL_LYRICS = 7L * 24 * 60 * 60 * 1000
private const val TTL_STATS = 60L * 1000
private const val TTL_PODCAST = 10L * 60 * 1000
private const val TTL_PODCAST_LIST = 60L * 1000

private fun PodcastShowDto.toModel() = PodcastShow(
    id = id,
    title = title,
    author = author,
    description = description,
    coverUrl = coverUrl,
    genres = genres,
    isFavorite = isFavorite,
    language = language,
    lastError = lastError,
    rejectedLang = rejectedLang,
)

private fun PodcastEpisodeDto.toModel() = PodcastEpisode(
    id = id,
    showId = showId,
    title = title,
    description = description,
    publishedAt = publishedAt,
    duration = duration,
    durationMs = durationMs,
    episodeNumber = episodeNumber,
    positionMs = positionMs,
    played = played,
    inProgress = inProgress,
    coverUrl = coverUrl,
    showTitle = showTitle,
    showAuthor = showAuthor,
)

/** Ключ локального зеркала запретов в ApiCacheStore (без TTL: живёт до снятия). */
private const val DISLIKE_KEY = "dislikes"

const val WAVE_WARM_AHEAD = 3

@Singleton
class MusicRepository @Inject constructor(
    private val servers: ServerSource,
    private val cache: ApiCacheStore,
    private val json: Json,
    private val offline: OfflineModeSource,
    okHttp: okhttp3.OkHttpClient,
    private val lyricsSettings: LyricsSettings,
    private val waveGenresSettings: WaveGenresSettings? = null,
) : com.ozgen.navicloud.playback.PlaybackMedia {
    private val lrcLib = com.ozgen.navicloud.core.network.LrcLibClient(okHttp, json)

    private suspend fun api() = servers.activeClient().api

    /** Oturum içi: error 50 yemiş playlist id'leri — UI kalıcı olarak salt-okunura düşer. */
    private val playlistReadOnlyIds = MutableStateFlow<Set<String>>(emptySet())

    // Reaktivite sinyalleri: cache invalidation VM'lerin bellek-içi listelerini
    // uyandırmaz — mutasyon sonrası sürüm artar, açık ekranlar dinleyip tazelenir.
    private val _playlistsVersion = MutableStateFlow(0)
    val playlistsVersion: StateFlow<Int> = _playlistsVersion

    private val _starredVersion = MutableStateFlow(0)
    val starredVersion: StateFlow<Int> = _starredVersion

    // Первый запрос волны после запуска приложения всегда идёт в сеть:
    // «обновлять при каждом заходе» — требование, а не эффект смены даты.
    private var waveBuiltThisRun = false
    // Режим жанров, с которым собран дневной кэш волны: после переключателя
    // в настройках следующий заход обязан собрать свежую волну.
    private var waveBuiltWithTrackGenres: Boolean? = null

    private suspend fun trackGenresEnabled(): Boolean =
        waveGenresSettings?.trackGenresEnabled?.first() ?: true

    /**
     * Префикс ключей кэша. Версия в нём — рубильник: когда сервер получает
     * исправление, которое клиент кэшировал (пустой список треков, обложки
     * артистов), старые записи иначе живут до истечения TTL и человек видит
     * «не работает» даже после обновления приложения. Поднимать при таких
     * изменениях — старые ключи просто перестают читаться.
     */
    private suspend fun serverPrefix(): String =
        // c4 (2026-12-19): личная библиотека и новые полки — старые кэши `albums:*`,
        // `artists`, `artist:*` и `foryou:wave` могли хранить прежний общий каталог.
        "${servers.activeServer.first()?.id ?: 0}:c4:"

    /**
     * Offline-first okuma: TTL içinde cache'ten (ağa hiç çıkmadan), bayatsa
     * ağdan çekip cache'i tazeler; ağ hatasında bayat cache'e düşer. Offline
     * modda her zaman cache — yoksa açık hata. force=true (pull-to-refresh)
     * TTL'i atlar ama hata durumunda yine cache'e düşer.
     */
    private suspend inline fun <reified T> cached(
        key: String,
        ttlMs: Long,
        force: Boolean = false,
        fetch: () -> T,
    ): T {
        val fullKey = serverPrefix() + key
        val offline = offline.offlineMode.first()
        val entry = cache.get(fullKey)
        val decoded: T? = entry?.let { e ->
            runCatching { json.decodeFromString<T>(e.json) }.getOrNull()
        }
        val fresh = entry != null && System.currentTimeMillis() - entry.updatedAt < ttlMs
        if (decoded != null && (offline || (fresh && !force))) return decoded
        if (offline) throw IllegalStateException(com.ozgen.navicloud.i18n.I18n.strings.offlineContentUnavailable)
        return try {
            val value = fetch()
            cache.put(CachedEntry(fullKey, json.encodeToString(value), System.currentTimeMillis()))
            value
        } catch (e: Exception) {
            decoded ?: throw e
        }
    }

    /** Mutasyon sonrası ilgili cache anahtarlarını düşürür (prefix eşleşmesi). */
    private suspend fun invalidate(vararg keyPrefixes: String) {
        val prefix = serverPrefix()
        keyPrefixes.forEach { cache.deleteByPrefix(prefix + it) }
    }

    /**
     * Главная: серверные полки (`/api/home`) — новинки, жанры, чарты. Локального
     * кэша нет: сервер держит общий для всех устройств снимок 6 часов, а `force`
     * пересобирает его (pull-to-refresh).
     */
    suspend fun home(force: Boolean = false): List<HomeShelf> {
        val response = servers.activeClient().dmu.home(force)
        if (response.failed) throw IllegalStateException(response.error ?: "Не удалось загрузить главную")
        return response.shelves.map { shelf ->
            HomeShelf(
                key = shelf.key,
                kind = shelf.kind,
                genre = shelf.genre,
                title = shelf.title,
                songs = shelf.songs.map { it.toModel() },
                subgenres = shelf.subgenres,
            )
        }
    }

    /**
     * Год выпуска для «О треке». В карточках Deezer даты релиза нет, поэтому
     * сервер догружает её один раз при первом открытии и запоминает.
     */
    suspend fun trackYear(songId: String): Int? {
        if (offline.offlineMode.first()) return null
        return servers.activeClient().dmu.trackInfo(songId).year?.takeIf { it > 0 }
    }

    /**
     * Личная статистика прослушивания. Короткий кеш по периоду, чтобы открытие
     * экрана не дёргало сервер каждый раз; pull-to-refresh передаёт force=true,
     * офлайн показывает последний снимок.
     */
    private fun podcastError(status: String?, error: String?): Nothing {
        val fallback = if (status.isNullOrBlank()) {
            "Не удалось загрузить подкасты"
        } else {
            "Не удалось загрузить подкасты ($status)"
        }
        throw IllegalStateException(error ?: fallback)
    }

    suspend fun podcastsHome(force: Boolean = false): PodcastHome =
        cached("podcast:home", TTL_PODCAST, force) {
            val response = servers.activeClient().dmu.podcastsHome(force)
            if (response.status != "ok") podcastError(response.status, response.error)
            PodcastHome(
                shelves = response.shelves.map { shelf ->
                    PodcastShelf(
                        key = shelf.key,
                        title = shelf.title,
                        shows = shelf.shows.map { it.toModel() },
                    )
                }
            )
        }

    suspend fun podcastsSearch(query: String, force: Boolean = false): List<PodcastShow> {
        val q = query.trim()
        if (q.isEmpty()) return emptyList()
        return cached("podcast:search:${q.lowercase()}", TTL_PODCAST, force) {
            val response = servers.activeClient().dmu.podcastsSearch(q)
            if (response.status != "ok") podcastError(response.status, response.error)
            response.shows.map { it.toModel() }
        }
    }

    suspend fun podcastShow(
        showId: String,
        force: Boolean = false,
        limit: Int? = null,
        offset: Int? = null,
    ): PodcastShowDetail =
        cached(
            "podcast:show:$showId:${limit ?: "all"}:${offset ?: 0}",
            TTL_PODCAST,
            force,
        ) {
            val response = servers.activeClient().dmu.podcastShow(
                showId,
                force,
                limit,
                offset,
            )
            if (response.status != "ok") podcastError(response.status, response.error)
            PodcastShowDetail(
                show = response.show.toModel(),
                episodes = response.episodes.map { it.toModel() },
                episodesTotal = response.episodesTotal.takeIf { it > 0 } ?: response.episodes.size,
                hasMore = response.hasMore,
                refreshError = response.refreshError,
            )
        }

    suspend fun setPodcastFavorite(showId: String, favorite: Boolean): Boolean {
        val response = servers.activeClient().dmu.setPodcastFavorite(
            showId, PodcastFavoriteRequest(favorite)
        )
        if (response.status != "ok") podcastError(response.status, response.error)
        invalidate("podcast:")
        return response.favorite
    }

    suspend fun podcastFavorites(force: Boolean = false): PodcastFavorites =
        cached("podcast:favorites", TTL_PODCAST_LIST, force) {
            val response = servers.activeClient().dmu.podcastFavorites()
            if (response.status != "ok") podcastError(response.status, response.error)
            PodcastFavorites(
                newEpisodes = response.newEpisodes.map { it.toModel() },
                shows = response.shows.map { it.toModel() },
            )
        }

    suspend fun podcastContinue(force: Boolean = false): PodcastContinue =
        cached("podcast:continue", TTL_PODCAST_LIST, force) {
            val response = servers.activeClient().dmu.podcastContinue()
            if (response.status != "ok") podcastError(response.status, response.error)
            PodcastContinue(episodes = response.episodes.map { it.toModel() })
        }

    suspend fun postPodcastProgress(
        episodeId: String,
        positionMs: Long,
        durationMs: Long?,
    ): PodcastProgressResult {
        val response = servers.activeClient().dmu.reportPodcastProgress(
            PodcastProgressRequest(
                episodeId = episodeId,
                positionMs = positionMs,
                durationMs = durationMs?.takeIf { it > 0 },
            )
        )
        if (response.status != "ok") podcastError(response.status, response.error)
        invalidate("podcast:favorites", "podcast:continue", "podcast:show:")
        return PodcastProgressResult(
            episodeId = response.episodeId,
            positionMs = response.positionMs,
            durationMs = response.durationMs,
            played = response.played,
            inProgress = response.inProgress,
        )
    }

    override suspend fun reportPodcastProgress(
        episodeId: String,
        positionMs: Long,
        durationMs: Long,
    ) {
        runCatching { postPodcastProgress(episodeId, positionMs, durationMs) }
    }

    /** Убрать выпуск из «Дослушать»: сервер удаляет личный прогресс. */
    suspend fun dismissPodcastProgress(episodeId: String) {
        val response = servers.activeClient().dmu.dismissPodcastProgress(episodeId)
        if (response.status != "ok") podcastError(response.status, response.error)
        invalidate("podcast:favorites", "podcast:continue", "podcast:show:")
    }

    suspend fun podcastStreamUrl(episodeId: String): String =
        servers.activeClient().podcastStreamUrl(episodeId)

    suspend fun podcastCoverUrl(showId: String): String =
        servers.activeClient().podcastCoverUrl(showId)

    suspend fun stats(period: StatsPeriod, force: Boolean = false): ListeningStats =
        cached("stats:${period.apiValue}", TTL_STATS, force) {
            val response = servers.activeClient().dmu.stats(period.apiValue)
            if (response.failed) {
                throw IllegalStateException(
                    response.error ?: com.ozgen.navicloud.i18n.I18n.strings.statsLoadError
                )
            }
            response.toModel()
        }

    suspend fun albumList(type: HomeSectionType, size: Int = 50, offset: Int = 0, force: Boolean = false): List<Album> =
        cached("albums:${type.name}:$size:$offset", TTL_LISTS, force) {
            api().getAlbumList2(type.subsonicType, size, offset)
                .unwrap().albumList2?.album.orEmpty().map { it.toModel() }
        }

    suspend fun albumsAlphabetical(size: Int = 100, offset: Int = 0, force: Boolean = false): List<Album> =
        cached("albums:alpha:$size:$offset", TTL_STABLE, force) {
            api().getAlbumList2("alphabeticalByName", size, offset)
                .unwrap().albumList2?.album.orEmpty().map { it.toModel() }
        }

    suspend fun album(id: String, force: Boolean = false): AlbumDetail =
        cached("album:$id", TTL_STABLE, force) {
            val dto = api().getAlbum(id).unwrap().album
                ?: throw IllegalStateException("Albüm bulunamadı")
            AlbumDetail(dto.toModel(), dto.song.map { it.toModel() })
        }

    suspend fun artists(force: Boolean = false): List<Artist> =
        cached("artists", TTL_LIBRARY, force) {
            api().getArtists().unwrap().artists?.index.orEmpty()
                .flatMap { it.artist }.map { it.toModel() }
        }

    suspend fun artist(id: String, force: Boolean = false): ArtistDetail =
        cached("artist:$id", TTL_STABLE, force) {
            coroutineScope {
                val artistDeferred = async { api().getArtist(id).unwrap().artist }
                val infoDeferred = async {
                    runCatching { api().getArtistInfo2(id).unwrap().artistInfo2 }.getOrNull()
                }
                val dto = artistDeferred.await() ?: throw IllegalStateException("Sanatçı bulunamadı")
                val info = infoDeferred.await()
                ArtistDetail(
                    artist = dto.toModel(),
                    albums = dto.album.map { it.toModel() },
                    biography = info?.biography?.takeIf { it.isNotBlank() },
                    similar = info?.similarArtist.orEmpty().map { it.toModel() },
                    imageUrl = info?.largeImageUrl.realImageUrlOrNull()
                        ?: dto.artistImageUrl.realImageUrlOrNull(),
                )
            }
        }

    /**
     * Экран артиста: `/api/artist/{id}` — вся дискография Deezer, топ и похожие.
     * Сервер кэширует ответ час; локальный кэш не нужен (pull-to-refresh честно
     * перезапрашивает экран).
     */
    suspend fun artistPage(id: String): ArtistPageData {
        val response = servers.activeClient().dmu.artistPage(id)
        if (response.failed) throw IllegalStateException(response.error ?: "Sanatçı bulunamadı")
        val artistDto = response.artist ?: throw IllegalStateException("Sanatçı bulunamadı")
        val artist = artistDto.toModel()
        val albums = response.albums.map { it.toModel() }
        val detail = ArtistDetail(
            artist = artist.copy(albumCount = albums.size),
            albums = albums,
            biography = null,
            similar = response.similar.map { it.toModel() },
            imageUrl = artist.artistImageUrl.realImageUrlOrNull(),
        )
        return ArtistPageData(detail = detail, top = response.top.map { it.toModel() })
    }

    private suspend fun currentUser(): String? = servers.activeServer.first()?.username

    /** Oturum içi error-50 hafızası cache SONRASI uygulanır (cache'te bayat editable kalmasın). */
    private fun Playlist.withSessionReadOnly(): Playlist =
        if (editable && id in playlistReadOnlyIds.value) copy(editable = false) else this

    suspend fun playlists(force: Boolean = false): List<Playlist> {
        val user = currentUser()
        return cached("playlists", TTL_LISTS, force) {
            api().getPlaylists().unwrap().playlists?.playlist.orEmpty().map { it.toModel(user) }
        }.map { it.withSessionReadOnly() }
    }

    suspend fun playlist(id: String, force: Boolean = false): PlaylistDetail {
        val user = currentUser()
        return cached("playlist:$id", TTL_LISTS, force) {
            val dto = api().getPlaylist(id).unwrap().playlist
                ?: throw IllegalStateException("Çalma listesi bulunamadı")
            PlaylistDetail(dto.toModel(user), dto.entry.map { it.toModel() })
        }.let { it.copy(playlist = it.playlist.withSessionReadOnly()) }
    }

    suspend fun search(query: String): SearchResult =
        cached("search:$query", TTL_SEARCH) {
            val r = api().search3(query).unwrap().searchResult3
            SearchResult(
                artists = r?.artist.orEmpty().map { it.toModel() }.distinctBy { it.id },
                albums = r?.album.orEmpty().map { it.toModel() }.distinctBy { it.id },
                songs = r?.song.orEmpty().map { it.toModel() }.distinctBy { it.id },
            )
        }

    suspend fun starred(force: Boolean = false): SearchResult =
        cached("starred", TTL_SEARCH, force) {
            val r = api().getStarred2().unwrap().starred2
            SearchResult(
                artists = r?.artist.orEmpty().map { it.toModel() }.distinctBy { it.id },
                albums = r?.album.orEmpty().map { it.toModel() }.distinctBy { it.id },
                songs = r?.song.orEmpty().map { it.toModel() }.distinctBy { it.id },
            )
        }

    suspend fun setStarred(starred: Boolean, songId: String? = null, albumId: String? = null, artistId: String? = null) {
        if (starred) api().star(songId, albumId, artistId).unwrap()
        else api().unstar(songId, albumId, artistId).unwrap()
        // Favori değişikliği görünen listeleri etkiler — ilgili cache'ler düşer.
        // Волну тоже сбрасываем: лайкнутый трек больше не должен всплывать в ней
        // как «новый», а «забытое любимое» — приходить со старым сердечком.
        invalidate("starred", "home", "foryou:rediscover", "foryou:wave")
        albumId?.let { invalidate("album:$it") }
        artistId?.let { invalidate("artist:$it") }
        _starredVersion.update { it + 1 }
    }

    override suspend fun scrobble(songId: String, submission: Boolean) {
        // Подкасты не участвуют в музыкальных скробблах/истории.
        if (songId.startsWith("pe_")) return
        // Приложение само шлёт точные секунды в /api/listens: говорим серверу
        // не писать приблизительную оценку по длительности трека.
        runCatching { api().scrobble(songId, submission, reportsTime = true).unwrap() }
    }

    override suspend fun reportListen(
        trackId: String?,
        seconds: Int,
        completed: Boolean,
        qualified: Boolean,
    ) {
        if (trackId != null && trackId.startsWith("pe_")) return
        runCatching {
            servers.activeClient().dmu.submitListen(
                ListenRequest(
                    trackId = trackId,
                    seconds = seconds,
                    completed = completed,
                    source = "app",
                    qualified = qualified,
                )
            ).unwrap()
        }
    }

    // --- «Не нравится» ---
    // Сервер умеет только писать запрет: метода «дай мои дизлайки» в Subsonic
    // нет. Поэтому локальная копия — единственный способ показать состояние
    // после перезапуска, а сеть отвечает лишь за запись. Нажатие без сети не
    // теряется: лежит в очереди до первой удачной отправки.

    private val dislikeMutex = Mutex()

    private suspend fun dislikeState(): DislikeState =
        cache.get(serverPrefix() + DISLIKE_KEY)
            ?.let { entry -> runCatching { json.decodeFromString<DislikeState>(entry.json) }.getOrNull() }
            ?: DislikeState()

    private suspend fun saveDislikeState(state: DislikeState) {
        cache.put(
            CachedEntry(
                key = serverPrefix() + DISLIKE_KEY,
                json = json.encodeToString(DislikeState.serializer(), state),
                updatedAt = System.currentTimeMillis(),
            ),
        )
    }

    suspend fun isDisliked(songId: String): Boolean {
        flushPendingDislikes()
        return songId in dislikeState().ids
    }

    /** Локальный снимок запретов без похода в сеть — для очереди, буфера и restore. */
    override suspend fun dislikedIds(): Set<String> = dislikeState().ids.toSet()

    /** Ставит или снимает запрет сразу локально; отправка — best effort. */
    suspend fun setDisliked(songId: String, disliked: Boolean) {
        dislikeMutex.withLock {
            saveDislikeState(dislikeState().withChange(songId, disliked))
            flushPendingLocked()
        }
    }

    /** Дослать накопленное: зовётся при любой сетевой активности. */
    suspend fun flushPendingDislikes() {
        dislikeMutex.withLock { flushPendingLocked() }
    }

    private suspend fun flushPendingLocked() {
        val state = dislikeState()
        if (state.pending.isEmpty()) return
        if (offline.offlineMode.first()) return
        val client = runCatching { api() }.getOrNull() ?: return
        var current = state
        for (entry in state.pending) {
            val result = runCatching {
                if (entry.disliked) client.dislike(entry.id).unwrap()
                else client.undislike(entry.id).unwrap()
            }
            // 70 = трека нет в каталоге. Повторять бессмысленно: очередь встанет навсегда.
            val done = result.isSuccess || (result.exceptionOrNull() as? SubsonicException)?.code == 70
            if (!done) break
            current = current.withoutPending(entry.id, entry.disliked)
        }
        if (current != state) saveDislikeState(current)
    }

    /** Прогрев открытого списка не зависит от размера очереди волны. */
    suspend fun warmVisible(songs: List<Song>) {
        if (songs.isEmpty() || offline.offlineMode.first()) return
        val ids = songs.asSequence().map { it.id }
            .filter { it.isNotBlank() && !it.startsWith("pe_") }
            .distinct().take(3).toList()
        if (ids.isNotEmpty()) warm(ids)
    }

    // --- Playlist mutasyonları ---
    // Ortak sarmalayıcı: error 50 (yetki/salt-okunur) → oturum içi hafıza + tipli hata;
    // başarıda ilgili cache anahtarları düşer.

    private suspend fun <T> mutatePlaylist(id: String, block: suspend () -> T): T {
        val result = try {
            block()
        } catch (e: SubsonicException) {
            if (e.code == 50) {
                playlistReadOnlyIds.update { it + id }
                throw PlaylistReadOnlyException(id)
            }
            throw e
        }
        invalidate("playlist:$id", "playlists")
        _playlistsVersion.update { it + 1 }
        return result
    }

    suspend fun addToPlaylist(playlistId: String, songIds: List<String>) {
        if (songIds.isEmpty()) return
        mutatePlaylist(playlistId) {
            api().updatePlaylist(playlistId, songIdsToAdd = songIds).unwrap()
        }
    }

    suspend fun renamePlaylist(id: String, name: String) {
        mutatePlaylist(id) { api().updatePlaylist(id, name = name.trim()).unwrap() }
    }

    /**
     * Index tabanlı çıkarma (duplicate güvenli). Sunucudaki GÜNCEL sıraya karşı korunmak
     * için önce cache'siz taze getPlaylist ile [expectedSongId] doğrulanır; tutmuyorsa
     * [PlaylistStaleException] — çağıran force-refresh yapmalı.
     */
    suspend fun removeFromPlaylist(id: String, index: Int, expectedSongId: String) {
        mutatePlaylist(id) {
            val fresh = api().getPlaylist(id).unwrap().playlist
                ?: throw PlaylistStaleException(id)
            if (fresh.entry.getOrNull(index)?.id != expectedSongId) throw PlaylistStaleException(id)
            api().updatePlaylist(id, songIndexesToRemove = listOf(index)).unwrap()
        }
    }

    /** Reorder = tam değiştirme. BOŞ liste bazı Navidrome sürümlerinde listeyi siler — guard ZORUNLU. */
    suspend fun reorderPlaylist(id: String, songIds: List<String>) {
        require(songIds.isNotEmpty()) { "Boş reorder listesi — sunucuda wipe riski" }
        mutatePlaylist(id) { api().replacePlaylist(id, songIds).unwrap() }
    }

    suspend fun deletePlaylist(id: String) {
        mutatePlaylist(id) { api().deletePlaylist(id).unwrap() }
    }

    /** Yeni çalma listesi oluşturur (opsiyonel başlangıç şarkılarıyla); oluşan listeyi döner. */
    suspend fun createPlaylist(name: String, songIds: List<String> = emptyList()): Playlist? {
        val r = api().createPlaylist(name, songIds.ifEmpty { null }).unwrap()
        invalidate("playlists")
        _playlistsVersion.update { it + 1 }
        return r.playlist?.toModel(currentUser())
    }

    /**
     * Playlist için "Öneriler" (YTM tarzı): seed sanatçılardan benzer şarkı toplar.
     * Katman 1 = getSimilarSongs2 (Last.fm agent gerektirir); seed başına boş dönerse
     * Katman 2 = search3 ile aynı sanatçının listede olmayan parçaları. Tümü sessiz
     * fail — hiçbir aday yoksa boş liste döner, UI bölümü hiç göstermez.
     */
    suspend fun playlistSuggestions(
        seedArtists: List<Pair<String, String?>>, // (artistId, artistName)
        excludeIds: Set<String>,
        limit: Int = 10,
    ): List<Song> {
        val candidates = LinkedHashMap<String, Song>()
        for ((artistId, artistName) in seedArtists) {
            val similar = similarSongs(artistId, 15)
            val pool = similar.ifEmpty {
                // Fallback: sanatçının kütüphanedeki diğer parçaları
                artistName?.let { name ->
                    runCatching {
                        api().search3(name, artistCount = 0, albumCount = 0, songCount = 20)
                            .unwrap().searchResult3?.song.orEmpty()
                            .map { it.toModel() }
                            .filter { it.artistId == artistId }
                    }.getOrDefault(emptyList())
                } ?: emptyList()
            }
            pool.forEach { s -> if (s.id !in excludeIds) candidates.putIfAbsent(s.id, s) }
        }
        return candidates.values.shuffled().take(limit)
    }

    suspend fun similarSongs(artistId: String, count: Int = 25): List<Song> =
        runCatching {
            api().getSimilarSongs2(artistId, count).unwrap().similarSongs2?.song.orEmpty().map { it.toModel() }
        }.getOrElse { emptyList() }

    private class LaunchWave(
        val key: String,
        val fresh: Deferred<Wave>,
        private val job: Job,
    ) {
        val first = CompletableDeferred<Wave>()
        val created = System.currentTimeMillis()
        @Volatile var starterIds: List<String> = emptyList()

        fun cancel() = job.cancel()
    }

    private val waveScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    @Volatile private var launchWave: LaunchWave? = null

    private suspend fun waveKey() = serverPrefix() + trackGenresEnabled()

    /**
     * Сессия волны живёт в скоупе репозитория, а не в LaunchedEffect экрана:
     * быстрый `/waveStart` и полная подборка стартуют параллельно, падение
     * полной подборки не отменяет уже готовый хед, а порядок композиции
     * экрана больше не решает, будет ли быстрый старт.
     */
    private fun startWaveSession(key: String, prefetch: suspend (Song) -> Unit): LaunchWave {
        val job = SupervisorJob(waveScope.coroutineContext[Job])
        val scope = CoroutineScope(waveScope.coroutineContext + job)
        val fresh = scope.async { wave(force = true) }
        val session = LaunchWave(key, fresh, job)
        val quick = scope.launch {
            val head = runCatching {
                val songs = api().waveStart().unwrap().wave?.song.orEmpty()
                Wave(songs.map { it.toModel() })
            }.getOrDefault(Wave())
            if (head.songs.isNotEmpty()) session.first.complete(head)
        }
        scope.launch {
            val result = try {
                fresh.await()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Throwable) {
                null
            }
            if (result == null || result.songs.isEmpty()) quick.join()
            if (!session.first.isCompleted) {
                session.first.complete(result ?: Wave())
            }
        }
        scope.launch {
            try {
                val first = session.first.await()
                val blocked = dislikedIds()
                val songs = first.songs.filterNot { it.id in blocked }.take(WAVE_WARM_AHEAD)
                if (songs.isNotEmpty() && waveKey() == key) {
                    launch { warm(songs.map { it.id }) }
                    prefetch(songs.first())
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Throwable) {
                // Предзагрузка не должна ронять сессию волны.
            }
        }
        return session
    }

    /** Быстрый пул и полная подборка запрашиваются параллельно. Проигрывает только плеер. */
    suspend fun prepareWave(prefetch: suspend (Song) -> Unit) {
        if (offline.offlineMode.first()) return
        val key = waveKey()
        val previous = launchWave
        if (previous != null && previous.key == key && !previous.first.isCancelled &&
            !previous.fresh.isCancelled && ForYouMixer.isFresh(previous.created)
        ) return
        previous?.cancel()
        launchWave = startWaveSession(key, prefetch)
    }

    /** Возвращает подготовленное начало один раз. Полный ответ подхватит дозаправка. */
    suspend fun firstWave(): Wave {
        if (offline.offlineMode.first()) return wave()
        val key = waveKey()
        var session = launchWave
        if (session != null && (session.key != key || !ForYouMixer.isFresh(session.created) ||
                session.first.isCancelled || session.fresh.isCancelled)
        ) {
            session.cancel()
            if (launchWave === session) launchWave = null
            session = null
        }
        if (session == null) {
            session = startWaveSession(key, prefetch = {})
            launchWave = session
        }
        if (session.starterIds.isNotEmpty()) return wave()
        val head = try {
            session.first.await()
        } catch (_: CancellationException) {
            currentCoroutineContext().ensureActive()
            return wave()
        } catch (_: Throwable) {
            return wave()
        }
        if (session.key != waveKey()) return wave(force = true)
        val blocked = dislikedIds()
        val songs = head.songs.filterNot { it.id in blocked }
        if (songs.isEmpty()) return wave()
        session.starterIds = songs.map { it.id }
        return Wave(songs, head.seed)
    }

    /**
     * DMU "wave": server-side endless radio over likes, plays and genre profile.
     *
     * Без seed первый пакет живёт 12 часов и **всегда пересобирается на старте
     * приложения** (флаг `waveBuiltThisRun`): волна должна обновляться при каждом
     * заходе. С `seedArtistId` / `seedTrackId` — явный режим, кэш не используется.
     */
    suspend fun wave(
        count: Int = WAVE_CHUNK_SIZE,
        seedArtistId: String? = null,
        force: Boolean = false,
        seedTrackId: String? = null,
        genre: String? = null,
        subgenre: String? = null,
    ): Wave {
        // Любой запрос волны доказывает, что сеть есть: очередь запретов уходит
        // здесь, а не по таймеру (таймер будил бы телефон зря).
        flushPendingDislikes()
        val trackGenres = trackGenresEnabled()
        if (
            !seedArtistId.isNullOrBlank() || !seedTrackId.isNullOrBlank() ||
            !genre.isNullOrBlank() || !subgenre.isNullOrBlank()
        ) {
            return fetchWave(
                count,
                seedArtistId,
                seedTrackId,
                null,
                genre = genre,
                subgenre = subgenre,
                trackGenres = trackGenres,
            )
        }
        val mustRefresh = force || !waveBuiltThisRun || waveBuiltWithTrackGenres != trackGenres
        waveBuiltThisRun = true
        waveBuiltWithTrackGenres = trackGenres
        val build: suspend () -> DailyWave = {
            val fetched = fetchWave(count, null, trackGenres = trackGenres)
            // Boş sonucu 12 saat cache'lemeyiz: Deezer bir dakika sustu diye raf kaybolmasın.
            if (fetched.songs.isEmpty()) throw IllegalStateException("empty wave")
            DailyWave(
                day = ForYouMixer.todayStamp(),
                songs = fetched.songs,
                seed = fetched.seed,
                builtAt = System.currentTimeMillis(),
            )
        }
        val cachedWave = runCatching { cached("foryou:wave", TTL_STABLE * 2, mustRefresh) { build() } }
            .getOrElse { return Wave() }
        if (ForYouMixer.isFresh(cachedWave.builtAt)) return Wave(cachedWave.songs, cachedWave.seed)
        return runCatching {
            val fresh = cached("foryou:wave", TTL_STABLE * 2, force = true) { build() }
            Wave(fresh.songs, fresh.seed)
        }.getOrDefault(Wave(cachedWave.songs, cachedWave.seed))
    }

    /**
     * Свежий кусок для предзагрузки/дозаправки очереди: всегда идёт в сеть,
     * не читает и не пишет дневной кэш `foryou:wave`, передаёт `exclude`.
     * Любая ошибка/неуспех деградирует в пустую волну, а не роняет плеер.
     */
    suspend fun waveChunk(
        count: Int = WAVE_CHUNK_SIZE,
        seedArtistId: String? = null,
        seedTrackId: String? = null,
        station: String? = null,
        genre: String? = null,
        subgenre: String? = null,
        excludeIds: Collection<String> = emptyList(),
    ): Wave {
        if (seedArtistId == null && seedTrackId == null && station == null &&
            genre == null && subgenre == null && excludeIds.isNotEmpty()
        ) {
            val session = launchWave
            if (session != null && session.starterIds == excludeIds.toList() &&
                session.key == waveKey() && ForYouMixer.isFresh(session.created)
            ) {
                if (launchWave === session) launchWave = null
                val result = runCatching { session.fresh.await() }
                    .onFailure {
                        if (it is CancellationException) currentCoroutineContext().ensureActive()
                    }
                    .getOrNull()
                session.cancel()
                val tail = result?.songs.orEmpty().filterNot { it.id in excludeIds }.take(count)
                if (tail.isNotEmpty()) return Wave(tail, result?.seed)
            }
        }
        flushPendingDislikes()
        return fetchWave(
            count = count,
            seedArtistId = seedArtistId,
            seedTrackId = seedTrackId,
            exclude = formatWaveExclude(excludeIds),
            station = station,
            genre = genre,
            subgenre = subgenre,
            trackGenres = trackGenresEnabled(),
        )
    }

    private suspend fun fetchWave(
        count: Int,
        seedArtistId: String?,
        seedTrackId: String? = null,
        exclude: String? = null,
        station: String? = null,
        genre: String? = null,
        subgenre: String? = null,
        trackGenres: Boolean = true,
    ): Wave =
        runCatching {
            val wave = api().getWave(
                count = count,
                seedArtistId = seedArtistId,
                seedTrackId = seedTrackId,
                exclude = exclude,
                station = station,
                genre = genre,
                subgenre = subgenre,
                trackGenres = if (trackGenres) "1" else "0",
            ).unwrap().wave
            Wave(
                songs = wave?.song.orEmpty().map { it.toModel() },
                seed = wave?.seed?.toModel(),
            )
        }.getOrDefault(Wave())

    /** Asks the server to resolve the sources of these tracks ahead of time (best effort). */
    suspend fun warm(ids: List<String>, upcoming: Boolean = false) {
        if (ids.isEmpty() || offline.offlineMode.first()) return
        val keys = ids.asSequence().filter { it.isNotBlank() && !it.startsWith("pe_") }
            .distinct().take(WAVE_WARM_AHEAD).toList()
        if (keys.isEmpty()) return
        runCatching { api().warm(keys.joinToString(","), if (upcoming) "next" else null).unwrap() }
    }

    /**
     * Söz: önce sunucu (getLyricsBySongId = gömülü + Navidrome .lrc sidecar), yoksa internet
     * fallback (LRCLIB, ayar açıksa + online + sanatçı/başlık varsa). Yalnız POZİTİF sonuç
     * cache'lenir → ayar sonradan açılınca yeniden denenir. Sessiz fail (hata → null).
     */
    suspend fun lyrics(
        songId: String,
        artist: String? = null,
        title: String? = null,
        album: String? = null,
        durationSec: Int? = null,
    ): Lyrics? {
        val key = serverPrefix() + "lyrics:$songId"
        // Pozitif cache
        cache.get(key)?.let { entry ->
            if (System.currentTimeMillis() - entry.updatedAt < TTL_LYRICS) {
                return runCatching { json.decodeFromString(Lyrics.serializer(), entry.json) }.getOrNull()
            }
        }
        // 1) Sunucu
        val server = runCatching {
            api().getLyricsBySongId(songId).unwrap().lyricsList?.structuredLyrics
        }.getOrNull().orEmpty()
        val best = server.firstOrNull { it.synced } ?: server.firstOrNull()
        var result = best
            ?.let { Lyrics(synced = it.synced, lines = it.line.map { l -> LyricsLine(l.start, l.value) }) }
            ?.takeIf { it.lines.isNotEmpty() }
        // 2) İnternet fallback (LRCLIB)
        if (result == null &&
            !offline.offlineMode.first() &&
            lyricsSettings.internetLyricsEnabled.first() &&
            !artist.isNullOrBlank() && !title.isNullOrBlank()
        ) {
            result = runCatching { lrcLib.fetch(artist, title, album, durationSec) }.getOrNull()
        }
        if (result != null) {
            runCatching {
                cache.put(CachedEntry(key, json.encodeToString(Lyrics.serializer(), result), System.currentTimeMillis()))
            }
        }
        return result
    }

    override suspend fun coverArtUrl(coverArtId: String?, size: Int?): String? {
        if (coverArtId != null && coverArtId.startsWith("pd_")) {
            return servers.activeClient().podcastCoverUrl(coverArtId)
        }
        return coverArtId?.let { servers.activeClient().coverArtUrl(it, size) }
    }

    override suspend fun streamUrl(songId: String, maxKbps: Int?, format: String?): String {
        if (songId.startsWith("pe_")) {
            return servers.activeClient().podcastStreamUrl(songId)
        }
        return servers.activeClient().streamUrl(songId, maxKbps, format)
    }

    suspend fun startScan(fullScan: Boolean): Pair<Boolean, Long> {
        val s = api().startScan(fullScan).unwrap().scanStatus
        return (s?.scanning ?: true) to (s?.count ?: 0)
    }

    suspend fun scanStatus(): Pair<Boolean, Long> {
        val s = api().getScanStatus().unwrap().scanStatus
        return (s?.scanning ?: false) to (s?.count ?: 0)
    }
}
