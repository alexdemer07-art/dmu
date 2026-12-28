package com.ozgen.navicloud.core.network.dto

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class PodcastHomeResponse(
    val status: String? = null,
    val error: String? = null,
    val shelves: List<PodcastShelfDto> = emptyList(),
)

@Serializable
data class PodcastShelfDto(
    val key: String = "",
    val title: String = "",
    val shows: List<PodcastShowDto> = emptyList(),
)

@Serializable
data class PodcastSearchResponse(
    val status: String? = null,
    val error: String? = null,
    val query: String = "",
    val shows: List<PodcastShowDto> = emptyList(),
)

@Serializable
data class PodcastShowDto(
    val id: String = "",
    val title: String = "",
    val author: String? = null,
    val description: String? = null,
    @SerialName("cover_url") val coverUrl: String? = null,
    val genres: List<String> = emptyList(),
    @SerialName("is_favorite") val isFavorite: Boolean = false,
    val language: String? = null,
    @SerialName("last_error") val lastError: String? = null,
    @SerialName("rejected_lang") val rejectedLang: Boolean = false,
)

@Serializable
data class PodcastEpisodeDto(
    val id: String = "",
    @SerialName("show_id") val showId: String = "",
    val title: String = "",
    val description: String? = null,
    @SerialName("published_at") val publishedAt: String? = null,
    val duration: Int? = null,
    @SerialName("duration_ms") val durationMs: Long = 0L,
    @SerialName("episode_number") val episodeNumber: Int? = null,
    @SerialName("position_ms") val positionMs: Long = 0L,
    val played: Boolean = false,
    @SerialName("in_progress") val inProgress: Boolean = false,
    @SerialName("cover_url") val coverUrl: String? = null,
    @SerialName("show_title") val showTitle: String? = null,
    @SerialName("show_author") val showAuthor: String? = null,
)

@Serializable
data class PodcastShowResponse(
    val status: String? = null,
    val error: String? = null,
    val show: PodcastShowDto = PodcastShowDto(),
    val episodes: List<PodcastEpisodeDto> = emptyList(),
    @SerialName("episodes_total") val episodesTotal: Int = 0,
    @SerialName("has_more") val hasMore: Boolean = false,
    @SerialName("refresh_error") val refreshError: String? = null,
)

@Serializable
data class PodcastFavoritesResponse(
    val status: String? = null,
    val error: String? = null,
    @SerialName("new_episodes") val newEpisodes: List<PodcastEpisodeDto> = emptyList(),
    val shows: List<PodcastShowDto> = emptyList(),
)

@Serializable
data class PodcastContinueResponse(
    val status: String? = null,
    val error: String? = null,
    val episodes: List<PodcastEpisodeDto> = emptyList(),
)

@Serializable
data class PodcastFavoriteRequest(val favorite: Boolean)

@Serializable
data class PodcastFavoriteResponse(
    val status: String? = null,
    val error: String? = null,
    @SerialName("show_id") val showId: String = "",
    val favorite: Boolean = false,
)

@Serializable
data class PodcastProgressRequest(
    @SerialName("episode_id") val episodeId: String,
    @SerialName("position_ms") val positionMs: Long,
    @SerialName("duration_ms") val durationMs: Long? = null,
)

@Serializable
data class PodcastProgressResponse(
    val status: String? = null,
    val error: String? = null,
    @SerialName("episode_id") val episodeId: String = "",
    @SerialName("position_ms") val positionMs: Long = 0L,
    @SerialName("duration_ms") val durationMs: Long = 0L,
    val played: Boolean = false,
    @SerialName("in_progress") val inProgress: Boolean = false,
)
