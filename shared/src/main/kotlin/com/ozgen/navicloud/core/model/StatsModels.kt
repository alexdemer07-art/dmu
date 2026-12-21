package com.ozgen.navicloud.core.model

import kotlinx.serialization.Serializable

/** Период экрана статистики: календарные неделя/месяц/год. */
enum class StatsPeriod(val apiValue: String) {
    WEEK("week"),
    MONTH("month"),
    YEAR("year"),
}

@Serializable
data class StatsSummary(
    val seconds: Int,
    val minutes: Double,
    val plays: Int,
    val uniqueTracks: Int,
    val uniqueArtists: Int,
)

@Serializable
data class StatsGenre(
    val name: String,
    val seconds: Int,
    val share: Double,
    val deltaShare: Double,
)

@Serializable
data class StatsArtist(
    val id: String?,
    val name: String,
    val coverArt: String?,
    val plays: Int,
    val seconds: Int,
)

@Serializable
data class StatsTrack(
    val id: String,
    val title: String,
    val artist: String,
    val artistId: String?,
    val coverArt: String?,
    val duration: Int,
    val plays: Int,
    val seconds: Int,
) {
    /** Карточка минимально достаточна, чтобы запустить трек из топа. */
    fun toSong(): Song = Song(
        id = id,
        title = title.ifBlank { "—" },
        album = null,
        albumId = null,
        artist = artist.ifBlank { null },
        artistId = artistId,
        coverArt = coverArt ?: id,
        duration = duration,
        track = null,
        discNumber = null,
        year = null,
        bitRate = null,
        suffix = null,
        contentType = null,
        size = null,
        starred = false,
    )
}

@Serializable
data class StatsActivityPoint(val key: String, val seconds: Int)

@Serializable
data class StatsActivity(val granularity: String, val points: List<StatsActivityPoint>)

@Serializable
data class StatsGenreChange(
    val name: String,
    val share: Double,
    val previousShare: Double,
    val deltaShare: Double,
)

@Serializable
data class StatsChanges(
    val genres: List<StatsGenreChange>,
    val newArtists: List<StatsArtist>,
)

@Serializable
data class ListeningStats(
    val period: StatsPeriod,
    val from: String,
    val to: String,
    val previousFrom: String,
    val previousTo: String,
    val hasPrevious: Boolean,
    val summary: StatsSummary,
    val topGenres: List<StatsGenre>,
    val topArtists: List<StatsArtist>,
    val topTracks: List<StatsTrack>,
    val activity: StatsActivity,
    val changes: StatsChanges,
)
