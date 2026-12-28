package com.ozgen.navicloud.core.network.dto

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/** Ответ `GET /api/stats/me`: личная статистика прослушивания за период. */
@Serializable
data class StatsResponse(
    val status: String? = null,
    val error: String? = null,
    val period: String = "month",
    @SerialName("from") val fromDate: String = "",
    @SerialName("to") val toDate: String = "",
    @SerialName("previous_from") val previousFrom: String = "",
    @SerialName("previous_to") val previousTo: String = "",
    @SerialName("has_previous") val hasPrevious: Boolean = false,
    val summary: StatsSummaryDto = StatsSummaryDto(),
    @SerialName("top_genres") val topGenres: List<StatsGenreDto> = emptyList(),
    @SerialName("top_artists") val topArtists: List<StatsArtistDto> = emptyList(),
    @SerialName("top_tracks") val topTracks: List<StatsTrackDto> = emptyList(),
    val activity: StatsActivityDto = StatsActivityDto(),
    val changes: StatsChangesDto = StatsChangesDto(),
) {
    val failed: Boolean get() = status == "failed"
}

@Serializable
data class StatsSummaryDto(
    val seconds: Int = 0,
    val minutes: Double = 0.0,
    val plays: Int = 0,
    @SerialName("unique_tracks") val uniqueTracks: Int = 0,
    @SerialName("unique_artists") val uniqueArtists: Int = 0,
)

@Serializable
data class StatsGenreDto(
    val name: String = "",
    val seconds: Int = 0,
    val share: Double = 0.0,
    @SerialName("delta_share") val deltaShare: Double = 0.0,
)

@Serializable
data class StatsArtistDto(
    @SerialName("artist_id") val artistId: String? = null,
    val name: String = "",
    @SerialName("cover_art") val coverArt: String? = null,
    val plays: Int = 0,
    val seconds: Int = 0,
)

@Serializable
data class StatsTrackDto(
    @SerialName("track_id") val trackId: String = "",
    val title: String = "",
    val artist: String = "",
    @SerialName("artist_id") val artistId: String? = null,
    @SerialName("cover_art") val coverArt: String? = null,
    val duration: Int = 0,
    val plays: Int = 0,
    val seconds: Int = 0,
)

@Serializable
data class StatsActivityDto(
    val granularity: String = "day",
    val points: List<StatsActivityPointDto> = emptyList(),
)

@Serializable
data class StatsActivityPointDto(
    val key: String = "",
    val seconds: Int = 0,
)

@Serializable
data class StatsChangesDto(
    val genres: List<StatsGenreChangeDto> = emptyList(),
    @SerialName("new_artists") val newArtists: List<StatsArtistDto> = emptyList(),
)

@Serializable
data class StatsGenreChangeDto(
    val name: String = "",
    val share: Double = 0.0,
    @SerialName("previous_share") val previousShare: Double = 0.0,
    @SerialName("delta_share") val deltaShare: Double = 0.0,
)
