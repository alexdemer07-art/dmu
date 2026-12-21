package com.ozgen.navicloud.ui.screens.stats

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import androidx.navigation.NavController
import com.ozgen.navicloud.core.model.ListeningStats
import com.ozgen.navicloud.core.model.StatsActivity
import com.ozgen.navicloud.core.model.StatsArtist
import com.ozgen.navicloud.core.model.StatsGenre
import com.ozgen.navicloud.core.model.StatsGenreChange
import com.ozgen.navicloud.core.model.StatsPeriod
import com.ozgen.navicloud.core.model.StatsTrack
import com.ozgen.navicloud.data.MusicRepository
import com.ozgen.navicloud.i18n.Strings
import com.ozgen.navicloud.playback.PlayerController
import com.ozgen.navicloud.ui.LocalAppContainer
import com.ozgen.navicloud.ui.components.Artwork
import com.ozgen.navicloud.ui.components.NaviChip
import com.ozgen.navicloud.ui.components.NaviRefreshBox
import com.ozgen.navicloud.ui.components.formatDuration
import com.ozgen.navicloud.ui.components.formatDurationLong
import com.ozgen.navicloud.ui.containerViewModel
import com.ozgen.navicloud.ui.i18n.LocalStrings
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

data class StatsUiState(
    val period: StatsPeriod = StatsPeriod.MONTH,
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val stats: ListeningStats? = null,
    val error: String? = null,
)

class StatsViewModel(private val repo: MusicRepository) : ViewModel() {
    private val _state = MutableStateFlow(StatsUiState())
    val state: StateFlow<StatsUiState> = _state.asStateFlow()

    init {
        load(StatsPeriod.MONTH, force = false)
    }

    fun selectPeriod(period: StatsPeriod) {
        if (period == _state.value.period && _state.value.stats != null) return
        _state.update {
            it.copy(period = period, loading = true, refreshing = false, stats = null, error = null)
        }
        load(period, force = false)
    }

    fun refresh() = load(_state.value.period, force = true)

    private fun load(period: StatsPeriod, force: Boolean) {
        viewModelScope.launch {
            val hasData = _state.value.stats != null && _state.value.period == period
            _state.update {
                if (it.period == period) {
                    it.copy(
                        loading = !hasData && !force,
                        refreshing = force,
                        error = null,
                    )
                } else {
                    it
                }
            }
            runCatching { repo.stats(period, force) }
                .onSuccess { result ->
                    _state.update {
                        if (it.period == period) {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                stats = result,
                                error = null,
                            )
                        } else {
                            it
                        }
                    }
                }
                .onFailure { failure ->
                    _state.update {
                        if (it.period == period) {
                            it.copy(
                                loading = false,
                                refreshing = false,
                                error = failure.message,
                            )
                        } else {
                            it
                        }
                    }
                }
        }
    }
}

@Composable
fun StatsScreen(
    navController: NavController,
    vm: StatsViewModel = containerViewModel { StatsViewModel(it.music) },
) {
    val strings = LocalStrings.current
    val state by vm.state.collectAsStateWithLifecycle()
    val container = LocalAppContainer.current
    val player = container.player

    Column(Modifier.fillMaxSize()) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            IconButton(onClick = { navController.popBackStack() }) {
                Icon(
                    Icons.AutoMirrored.Rounded.ArrowBack,
                    contentDescription = strings.commonBack,
                )
            }
            Text(
                strings.statsTitle,
                style = MaterialTheme.typography.headlineSmall,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            IconButton(onClick = { vm.refresh() }, enabled = !state.refreshing) {
                Icon(
                    Icons.Rounded.Refresh,
                    contentDescription = strings.commonRefresh,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }

        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) {
            Column(
                Modifier.widthIn(max = 900.dp).fillMaxWidth().fillMaxSize(),
            ) {
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    StatsPeriod.entries.forEach { period ->
                        NaviChip(
                            selected = state.period == period,
                            label = periodLabel(period, strings),
                            onClick = { vm.selectPeriod(period) },
                        )
                    }
                }

                when {
                    state.loading && state.stats == null -> {
                        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                            CircularProgressIndicator()
                        }
                    }
                    state.stats == null -> {
                        StatsErrorBox(
                            message = state.error ?: strings.statsLoadError,
                            strings = strings,
                            onRetry = { vm.refresh() },
                        )
                    }
                    else -> {
                        val stats = state.stats
                        if (stats == null) {
                            StatsErrorBox(
                                message = state.error ?: strings.statsLoadError,
                                strings = strings,
                                onRetry = { vm.refresh() },
                            )
                        } else {
                            NaviRefreshBox(
                                isRefreshing = state.refreshing,
                                onRefresh = { vm.refresh() },
                                modifier = Modifier.fillMaxSize(),
                            ) {
                                StatsContent(
                                    stats = stats,
                                    error = state.error,
                                    strings = strings,
                                    player = player,
                                    navController = navController,
                                    onRetry = { vm.refresh() },
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun StatsErrorBox(
    message: String,
    strings: Strings,
    onRetry: () -> Unit,
) {
    Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Text(message, style = MaterialTheme.typography.bodyLarge, color = MaterialTheme.colorScheme.error)
            Spacer(Modifier.height(12.dp))
            TextButton(onClick = onRetry) { Text(strings.statsRetry) }
        }
    }
}

@Composable
private fun StatsContent(
    stats: ListeningStats,
    error: String?,
    strings: Strings,
    player: PlayerController,
    navController: NavController,
    onRetry: () -> Unit,
) {
    val isEmpty = stats.summary.plays == 0 && stats.summary.seconds == 0
    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item(key = "range") {
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    periodRange(stats),
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                if (error != null) {
                    TextButton(onClick = onRetry) { Text(strings.statsRetry) }
                }
            }
        }
        if (isEmpty) {
            item(key = "empty") {
                StatsCard {
                    Column(
                        Modifier.fillMaxWidth().padding(vertical = 28.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                    ) {
                        Text(strings.statsEmptyTitle, style = MaterialTheme.typography.titleMedium)
                        Spacer(Modifier.height(6.dp))
                        Text(
                            strings.statsEmptyHint,
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
            return@LazyColumn
        }

        item(key = "summary") { SummaryCards(stats, strings) }

        if (stats.topGenres.isNotEmpty()) {
            item(key = "genres") {
                StatsCard {
                    SectionTitle(strings.statsTopGenres)
                    GenresBlock(stats.topGenres, strings)
                }
            }
        }

        item(key = "activity") {
            StatsCard {
                SectionTitle(strings.statsActivity)
                ActivityChart(stats.activity)
            }
        }

        if (stats.topArtists.isNotEmpty()) {
            item(key = "artists") {
                StatsCard {
                    SectionTitle(strings.statsTopArtists)
                    stats.topArtists.forEachIndexed { index, artist ->
                        ArtistRow(
                            rank = index + 1,
                            artist = artist,
                            strings = strings,
                            onClick = artist.id?.let { id ->
                                { navController.navigate("artist/$id") }
                            },
                        )
                    }
                }
            }
        }

        if (stats.topTracks.isNotEmpty()) {
            item(key = "tracks") {
                StatsCard {
                    SectionTitle(strings.statsTopTracks)
                    val songs = stats.topTracks.map { it.toSong() }
                    stats.topTracks.forEachIndexed { index, track ->
                        TrackRow(
                            rank = index + 1,
                            track = track,
                            strings = strings,
                            onClick = {
                                player.play(
                                    songs = songs,
                                    startIndex = index,
                                    context = null,
                                    contextLabel = strings.statsTopTracks,
                                )
                            },
                        )
                    }
                }
            }
        }

        item(key = "changes") {
            StatsCard {
                SectionTitle(strings.statsChanges)
                if (!stats.hasPrevious) {
                    Text(
                        strings.statsChangesEmpty,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                } else {
                    ChangesBlock(stats.changes.genres, stats.changes.newArtists, strings, navController)
                }
            }
        }
        item(key = "bottom-space") { Spacer(Modifier.height(24.dp)) }
    }
}

@Composable
private fun StatsCard(content: @Composable () -> Unit) {
    Column(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(16.dp))
            .background(MaterialTheme.colorScheme.surface)
            .padding(14.dp),
        content = { content() },
    )
}

@Composable
private fun SectionTitle(text: String) {
    Text(
        text,
        style = MaterialTheme.typography.titleMedium,
        fontWeight = FontWeight.SemiBold,
        modifier = Modifier.padding(bottom = 10.dp),
    )
}

@Composable
private fun SummaryCards(stats: ListeningStats, strings: Strings) {
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            SummaryCard(
                label = strings.statsSummaryHours,
                value = formatDurationLong(stats.summary.seconds, strings),
                modifier = Modifier.weight(1f),
            )
            SummaryCard(
                label = strings.statsSummaryTracks,
                value = stats.summary.uniqueTracks.toString(),
                modifier = Modifier.weight(1f),
            )
        }
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            SummaryCard(
                label = strings.statsSummaryArtists,
                value = stats.summary.uniqueArtists.toString(),
                modifier = Modifier.weight(1f),
            )
            SummaryCard(
                label = strings.statsSummaryPlays,
                value = stats.summary.plays.toString(),
                modifier = Modifier.weight(1f),
            )
        }
    }
}

@Composable
private fun SummaryCard(label: String, value: String, modifier: Modifier = Modifier) {
    Column(
        modifier
            .clip(RoundedCornerShape(16.dp))
            .background(MaterialTheme.colorScheme.surface)
            .padding(14.dp),
    ) {
        Text(
            label,
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 2,
        )
        Spacer(Modifier.height(6.dp))
        Text(
            value,
            style = MaterialTheme.typography.headlineSmall,
            fontWeight = FontWeight.SemiBold,
        )
    }
}

private val GenreColors = listOf(
    Color(0xFF7C6CFF),
    Color(0xFFFF8FB1),
    Color(0xFFFFB38A),
    Color(0xFFFFD166),
    Color(0xFF72D6B3),
    Color(0xFF78B7FF),
)

@Composable
private fun GenresBlock(genres: List<StatsGenre>, strings: Strings) {
    val total = genres.sumOf { it.seconds }.coerceAtLeast(1)
    Row(
        Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        val trackColor = MaterialTheme.colorScheme.surfaceContainerHigh
        Canvas(Modifier.size(132.dp)) {
            drawArc(
                color = trackColor,
                startAngle = -90f,
                sweepAngle = 360f,
                useCenter = false,
                style = Stroke(width = 24.dp.toPx(), cap = StrokeCap.Butt),
            )
            var start = -90f
            genres.forEachIndexed { index, genre ->
                val sweep = (genre.seconds.toFloat() / total.toFloat()) * 360f
                if (sweep > 0f) {
                    drawArc(
                        color = GenreColors[index % GenreColors.size],
                        startAngle = start,
                        sweepAngle = sweep,
                        useCenter = false,
                        style = Stroke(width = 24.dp.toPx(), cap = StrokeCap.Butt),
                    )
                }
                start += sweep
            }
        }
        Spacer(Modifier.width(16.dp))
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            genres.forEachIndexed { index, genre ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Box(
                        Modifier
                            .size(10.dp)
                            .clip(CircleShape)
                            .background(GenreColors[index % GenreColors.size]),
                    )
                    Spacer(Modifier.width(8.dp))
                    Text(
                        genreLabel(genre.name, strings),
                        style = MaterialTheme.typography.bodyMedium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        "${(genre.share * 100).roundToInt()}%",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

@Composable
private fun ActivityChart(activity: StatsActivity) {
    val points = activity.points
    if (points.isEmpty()) return
    val maxSeconds = points.maxOf { it.seconds }.coerceAtLeast(1)
    val barColor = MaterialTheme.colorScheme.primary
    val dimColor = MaterialTheme.colorScheme.surfaceContainerHigh
    Column {
        Canvas(Modifier.fillMaxWidth().height(140.dp)) {
            val count = points.size.coerceAtLeast(1)
            val gap = 3.dp.toPx()
            val barWidth = ((size.width - gap * (count - 1)) / count).coerceAtLeast(2f)
            val radius = CornerRadius(barWidth / 2f, barWidth / 2f)
            points.forEachIndexed { index, point ->
                val x = index * (barWidth + gap)
                val height = (point.seconds.toFloat() / maxSeconds.toFloat()) * size.height
                val barHeight = height.coerceAtLeast(if (point.seconds > 0) 3.dp.toPx() else 0f)
                if (barHeight > 0f) {
                    drawRoundRect(
                        color = if (point.seconds > 0) barColor else dimColor,
                        topLeft = Offset(x, size.height - barHeight),
                        size = Size(barWidth, barHeight),
                        cornerRadius = radius,
                    )
                }
            }
        }
        Spacer(Modifier.height(6.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            val labels = listOfNotNull(
                points.firstOrNull(),
                points.getOrNull(points.size / 2),
                points.lastOrNull(),
            ).distinctBy { it.key }
            labels.forEach { point ->
                Text(
                    pointLabel(point.key, activity.granularity),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

@Composable
private fun ArtistRow(
    rank: Int,
    artist: StatsArtist,
    strings: Strings,
    onClick: (() -> Unit)?,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
            .padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            rank.toString(),
            style = MaterialTheme.typography.titleSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.width(24.dp),
        )
        Artwork(
            coverArt = artist.coverArt ?: artist.id,
            sizePx = 160,
            cornerRadius = 22.dp,
            modifier = Modifier.size(44.dp),
        )
        Spacer(Modifier.width(10.dp))
        Column(Modifier.weight(1f)) {
            Text(
                artist.name,
                style = MaterialTheme.typography.bodyLarge,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                "${strings.statsSummaryPlays}: ${artist.plays}",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Text(
            formatDurationLong(artist.seconds, strings),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@Composable
private fun TrackRow(
    rank: Int,
    track: StatsTrack,
    strings: Strings,
    onClick: () -> Unit,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .clickable(onClick = onClick)
            .padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            rank.toString(),
            style = MaterialTheme.typography.titleSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.width(24.dp),
        )
        Artwork(
            coverArt = track.coverArt ?: track.id,
            sizePx = 160,
            cornerRadius = 8.dp,
            modifier = Modifier.size(44.dp),
        )
        Spacer(Modifier.width(10.dp))
        Column(Modifier.weight(1f)) {
            Text(
                track.title,
                style = MaterialTheme.typography.bodyLarge,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                track.artist.ifBlank { "—" },
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        Column(horizontalAlignment = Alignment.End) {
            Text(
                formatDurationLong(track.seconds, strings),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text(
                "${strings.statsSummaryPlays}: ${track.plays}",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
private fun ChangesBlock(
    genreChanges: List<StatsGenreChange>,
    newArtists: List<StatsArtist>,
    strings: Strings,
    navController: NavController,
) {
    if (genreChanges.isEmpty() && newArtists.isEmpty()) {
        Text(
            strings.statsChangesEmpty,
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        return
    }
    if (genreChanges.isNotEmpty()) {
        Text(
            strings.statsTopGenres,
            style = MaterialTheme.typography.labelLarge,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Spacer(Modifier.height(6.dp))
        genreChanges.forEach { change ->
            val deltaPp = change.deltaShare * 100
            val positive = deltaPp >= 0
            Row(
                Modifier.fillMaxWidth().padding(vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    genreLabel(change.name, strings),
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    (if (positive) "+" else "") + "${(deltaPp * 10).roundToInt() / 10.0}%",
                    style = MaterialTheme.typography.bodyMedium,
                    color = if (positive) MaterialTheme.colorScheme.primary
                    else MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
    if (newArtists.isNotEmpty()) {
        Spacer(Modifier.height(12.dp))
        Text(
            strings.statsNewArtists,
            style = MaterialTheme.typography.labelLarge,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Spacer(Modifier.height(6.dp))
        newArtists.forEach { artist ->
            Row(
                Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .then(
                        if (artist.id != null) {
                            Modifier.clickable { navController.navigate("artist/${artist.id}") }
                        } else {
                            Modifier
                        }
                    )
                    .padding(vertical = 5.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Artwork(
                    coverArt = artist.coverArt ?: artist.id,
                    sizePx = 120,
                    cornerRadius = 18.dp,
                    modifier = Modifier.size(36.dp),
                )
                Spacer(Modifier.width(10.dp))
                Text(
                    artist.name,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    formatDurationLong(artist.seconds, strings),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

private fun periodLabel(period: StatsPeriod, strings: Strings): String = when (period) {
    StatsPeriod.WEEK -> strings.statsPeriodWeek
    StatsPeriod.MONTH -> strings.statsPeriodMonth
    StatsPeriod.YEAR -> strings.statsPeriodYear
}

private fun genreLabel(name: String, strings: Strings): String =
    if (name.isBlank() || name == "Без жанра") strings.statsUnknownGenre else name

private fun periodRange(stats: ListeningStats): String {
    fun dayMonth(iso: String): String {
        val value = iso.trim().take(10)
        return if (value.length == 10) "${value.substring(8, 10)}.${value.substring(5, 7)}" else value
    }
    return if (stats.period == StatsPeriod.YEAR) {
        stats.from.take(4)
    } else {
        "${dayMonth(stats.from)} — ${dayMonth(stats.to)}"
    }
}

private fun pointLabel(key: String, granularity: String): String {
    val value = key.trim()
    return if (granularity == "month") {
        if (value.length >= 7) value.substring(5, 7) else value
    } else {
        if (value.length >= 10) "${value.substring(8, 10)}.${value.substring(5, 7)}" else value
    }
}
