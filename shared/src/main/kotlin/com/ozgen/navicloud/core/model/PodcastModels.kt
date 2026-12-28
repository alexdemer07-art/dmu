package com.ozgen.navicloud.core.model

import kotlinx.serialization.Serializable

@Serializable
data class PodcastShow(
    val id: String,
    val title: String,
    val author: String? = null,
    val description: String? = null,
    val coverUrl: String? = null,
    val genres: List<String> = emptyList(),
    val isFavorite: Boolean = false,
    val language: String? = null,
    val lastError: String? = null,
    val rejectedLang: Boolean = false,
)

@Serializable
data class PodcastEpisode(
    val id: String,
    val showId: String,
    val title: String,
    val description: String? = null,
    val publishedAt: String? = null,
    val duration: Int? = null,
    val durationMs: Long = 0L,
    val episodeNumber: Int? = null,
    val positionMs: Long = 0L,
    val played: Boolean = false,
    val inProgress: Boolean = false,
    val coverUrl: String? = null,
    val showTitle: String? = null,
    val showAuthor: String? = null,
)

@Serializable
data class PodcastShelf(
    val key: String,
    val title: String,
    val shows: List<PodcastShow> = emptyList(),
)

@Serializable
data class PodcastHome(
    val shelves: List<PodcastShelf> = emptyList(),
)

@Serializable
data class PodcastShowDetail(
    val show: PodcastShow,
    val episodes: List<PodcastEpisode> = emptyList(),
    val episodesTotal: Int = episodes.size,
    val hasMore: Boolean = false,
    val refreshError: String? = null,
)

@Serializable
data class PodcastFavorites(
    val newEpisodes: List<PodcastEpisode> = emptyList(),
    val shows: List<PodcastShow> = emptyList(),
)

@Serializable
data class PodcastContinue(
    val episodes: List<PodcastEpisode> = emptyList(),
)

data class PodcastProgressResult(
    val episodeId: String,
    val positionMs: Long,
    val durationMs: Long,
    val played: Boolean,
    val inProgress: Boolean,
)
