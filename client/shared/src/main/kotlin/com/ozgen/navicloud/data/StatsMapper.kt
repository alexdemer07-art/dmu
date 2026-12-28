package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.ListeningStats
import com.ozgen.navicloud.core.model.StatsActivity
import com.ozgen.navicloud.core.model.StatsActivityPoint
import com.ozgen.navicloud.core.model.StatsArtist
import com.ozgen.navicloud.core.model.StatsChanges
import com.ozgen.navicloud.core.model.StatsGenre
import com.ozgen.navicloud.core.model.StatsGenreChange
import com.ozgen.navicloud.core.model.StatsPeriod
import com.ozgen.navicloud.core.model.StatsSummary
import com.ozgen.navicloud.core.model.StatsTrack
import com.ozgen.navicloud.core.network.dto.StatsArtistDto
import com.ozgen.navicloud.core.network.dto.StatsResponse

internal fun StatsArtistDto.toModel() = StatsArtist(
    id = artistId?.takeIf { it.isNotBlank() },
    name = name.ifBlank { "—" },
    coverArt = coverArt?.takeIf { it.isNotBlank() },
    plays = plays,
    seconds = seconds,
)

internal fun StatsResponse.toModel(): ListeningStats {
    val periodValue = when (period.trim().lowercase()) {
        "week" -> StatsPeriod.WEEK
        "year" -> StatsPeriod.YEAR
        else -> StatsPeriod.MONTH
    }
    return ListeningStats(
        period = periodValue,
        from = fromDate,
        to = toDate,
        previousFrom = previousFrom,
        previousTo = previousTo,
        hasPrevious = hasPrevious,
        summary = StatsSummary(
            seconds = summary.seconds,
            minutes = summary.minutes,
            plays = summary.plays,
            uniqueTracks = summary.uniqueTracks,
            uniqueArtists = summary.uniqueArtists,
        ),
        topGenres = topGenres.map {
            StatsGenre(
                name = it.name.ifBlank { "—" },
                seconds = it.seconds,
                share = it.share,
                deltaShare = it.deltaShare,
            )
        },
        topArtists = topArtists.map { it.toModel() },
        topTracks = topTracks.map {
            StatsTrack(
                id = it.trackId,
                title = it.title.ifBlank { "—" },
                artist = it.artist,
                artistId = it.artistId,
                coverArt = it.coverArt,
                duration = it.duration,
                plays = it.plays,
                seconds = it.seconds,
            )
        },
        activity = StatsActivity(
            granularity = activity.granularity,
            points = activity.points.map { StatsActivityPoint(it.key, it.seconds) },
        ),
        changes = StatsChanges(
            genres = changes.genres.map {
                StatsGenreChange(
                    name = it.name,
                    share = it.share,
                    previousShare = it.previousShare,
                    deltaShare = it.deltaShare,
                )
            },
            newArtists = changes.newArtists.map { it.toModel() },
        ),
    )
}
