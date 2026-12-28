package com.ozgen.navicloud.core.network

import com.ozgen.navicloud.core.network.dto.ArtistPageResponse
import com.ozgen.navicloud.core.network.dto.HomeResponse
import com.ozgen.navicloud.core.network.dto.ImportCommitRequest
import com.ozgen.navicloud.core.network.dto.ImportCommitResponse
import com.ozgen.navicloud.core.network.dto.ImportResolveResponse
import com.ozgen.navicloud.core.network.dto.ImportTextRequest
import com.ozgen.navicloud.core.network.dto.PodcastContinueResponse
import com.ozgen.navicloud.core.network.dto.PodcastFavoriteRequest
import com.ozgen.navicloud.core.network.dto.PodcastFavoriteResponse
import com.ozgen.navicloud.core.network.dto.PodcastFavoritesResponse
import com.ozgen.navicloud.core.network.dto.PodcastHomeResponse
import com.ozgen.navicloud.core.network.dto.PodcastProgressRequest
import com.ozgen.navicloud.core.network.dto.PodcastProgressResponse
import com.ozgen.navicloud.core.network.dto.PodcastSearchResponse
import com.ozgen.navicloud.core.network.dto.PodcastShowResponse
import com.ozgen.navicloud.core.network.dto.StatsResponse
import com.ozgen.navicloud.core.network.dto.SubsonicEnvelope
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query

/** Пакет точного прослушанного времени для `POST /api/listens`. */
@Serializable
data class ListenRequest(
    @SerialName("track_id") val trackId: String? = null,
    val seconds: Int,
    val completed: Boolean = false,
    val source: String = "app",
    /** Один раз на трек после ≥30 секунд: сервер засчитывает его в постоянную статистику. */
    val qualified: Boolean = false,
)

/** Ответ `/api/track/{id}/info`: год выпуска, если сервер его знает или догрузил у Deezer. */
@Serializable
data class TrackInfoResponse(
    val status: String? = null,
    @SerialName("track_id") val trackId: String? = null,
    val year: Int? = null,
)

/**
 * Наш `/api/…` (каталог, лайки, импорт) — не Subsonic. Авторизация та же:
 * клиент подставляет `u`+`t`+`s` тем же interceptor'ом, что и для `/rest`.
 */
interface DmuApi {

    /** Главная: серверные полки (новинки, жанры, чарты); `force` пересобирает кэш. */
    @GET("home")
    suspend fun home(@Query("force") force: Boolean = false): HomeResponse

    /** Экран артиста: полная дискография, Deezer-топ и похожие. */
    @GET("artist/{id}")
    suspend fun artistPage(@Path("id") id: String): ArtistPageResponse

    /** Год выпуска трека для «О треке»; при пустой базе сервер один раз спросит Deezer. */
    @GET("track/{id}/info")
    suspend fun trackInfo(@Path("id") id: String): TrackInfoResponse

    @POST("import/resolve")
    suspend fun importResolve(@Body body: ImportTextRequest): ImportResolveResponse

    @POST("import/commit")
    suspend fun importCommit(@Body body: ImportCommitRequest): ImportCommitResponse

    /** Точные секунды прослушивания с нативного клиента (дашборд и волна). */
    @POST("listens")
    suspend fun submitListen(@Body body: ListenRequest): SubsonicEnvelope

    /** Личная статистика прослушивания за календарный week/month/year. */
    @GET("stats/me")
    suspend fun stats(@Query("period") period: String): StatsResponse

    @GET("podcasts/home")
    suspend fun podcastsHome(@Query("force") force: Boolean = false): PodcastHomeResponse

    @GET("podcasts/search")
    suspend fun podcastsSearch(
        @Query("q") q: String,
        @Query("limit") limit: Int = 25,
    ): PodcastSearchResponse

    @GET("podcasts/{showId}")
    suspend fun podcastShow(
        @Path("showId") showId: String,
        @Query("force") force: Boolean = false,
        @Query("limit") limit: Int? = null,
        @Query("offset") offset: Int? = null,
    ): PodcastShowResponse

    @POST("podcasts/{showId}/favorite")
    suspend fun setPodcastFavorite(
        @Path("showId") showId: String,
        @Body body: PodcastFavoriteRequest,
    ): PodcastFavoriteResponse

    @GET("podcasts/favorites")
    suspend fun podcastFavorites(): PodcastFavoritesResponse

    @GET("podcasts/continue")
    suspend fun podcastContinue(): PodcastContinueResponse

    @POST("podcasts/progress")
    suspend fun reportPodcastProgress(@Body body: PodcastProgressRequest): PodcastProgressResponse

    /** Убрать выпуск из «Дослушать»: сервер удаляет личный прогресс. */
    @DELETE("podcasts/progress/{episodeId}")
    suspend fun dismissPodcastProgress(
        @Path("episodeId") episodeId: String,
    ): PodcastProgressResponse
}
