package com.ozgen.navicloud.ui.screens.podcasts

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material.icons.rounded.CheckCircle
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Favorite
import androidx.compose.material.icons.rounded.FavoriteBorder
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import com.ozgen.navicloud.core.model.PodcastEpisode
import com.ozgen.navicloud.core.model.PodcastFavorites
import com.ozgen.navicloud.core.model.PodcastHome
import com.ozgen.navicloud.core.model.PodcastShow
import com.ozgen.navicloud.core.model.PodcastShowDetail
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.playback.podcastProgressFraction
import com.ozgen.navicloud.playback.podcastQueue
import com.ozgen.navicloud.playback.podcastResumePositionMs
import com.ozgen.navicloud.ui.LocalAppContainer
import com.ozgen.navicloud.ui.components.Artwork
import com.ozgen.navicloud.ui.components.NaviChip
import com.ozgen.navicloud.ui.components.PillSearchField
import com.ozgen.navicloud.ui.components.formatDuration
import com.ozgen.navicloud.ui.i18n.LocalStrings
import com.ozgen.navicloud.ui.rememberToaster
import com.ozgen.navicloud.ui.supportsPullToRefresh
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
fun PodcastsScreen(navController: NavHostController) {
    val s = LocalStrings.current
    val container = LocalAppContainer.current
    val music = container.music
    val player = container.player
    val toast = rememberToaster()
    val scope = rememberCoroutineScope()

    var tab by remember { mutableIntStateOf(0) }
    var home by remember { mutableStateOf<PodcastHome?>(null) }
    var homeLoading by remember { mutableStateOf(true) }
    var homeError by remember { mutableStateOf<String?>(null) }
    var query by remember { mutableStateOf("") }
    var results by remember { mutableStateOf<List<PodcastShow>?>(null) }
    var searching by remember { mutableStateOf(false) }
    var searchError by remember { mutableStateOf<String?>(null) }
    var favorites by remember { mutableStateOf<PodcastFavorites?>(null) }
    var favoritesLoading by remember { mutableStateOf(true) }
    var favoritesError by remember { mutableStateOf<String?>(null) }
    var continueEpisodes by remember { mutableStateOf<List<PodcastEpisode>?>(null) }
    var continueLoading by remember { mutableStateOf(true) }
    var continueError by remember { mutableStateOf<String?>(null) }

    suspend fun loadHome(force: Boolean) {
        homeLoading = true
        homeError = null
        runCatching { music.podcastsHome(force) }
            .onSuccess { home = it; homeError = null }
            .onFailure { if (home == null) homeError = it.message ?: s.podcastsLoadError }
        homeLoading = false
    }

    suspend fun loadFavorites(force: Boolean) {
        favoritesLoading = true
        favoritesError = null
        runCatching { music.podcastFavorites(force) }
            .onSuccess { favorites = it; favoritesError = null }
            .onFailure { favoritesError = it.message ?: s.podcastsLoadError }
        favoritesLoading = false
    }

    suspend fun loadContinue(force: Boolean) {
        continueLoading = true
        continueError = null
        runCatching { music.podcastContinue(force) }
            .onSuccess { continueEpisodes = it.episodes; continueError = null }
            .onFailure { continueError = it.message ?: s.podcastsLoadError }
        continueLoading = false
    }

    fun playEpisode(episode: PodcastEpisode) {
        scope.launch {
            val detail = runCatching { music.podcastShow(episode.showId) }.getOrNull()
            if (detail == null) {
                toast(s.podcastsLoadError)
                return@launch
            }
            val pair = podcastQueue(detail.episodes, episode.id, detail.show)
            if (pair == null) {
                toast(s.podcastsPlaybackError)
                return@launch
            }
            player.play(
                songs = pair.first,
                startIndex = pair.second,
                context = PlaybackContext.Podcast(episode.showId),
                contextLabel = detail.show.title,
                startPositionMs = podcastResumePositionMs(episode.positionMs, episode.durationMs),
            )
        }
    }

    fun removeFromContinue(episode: PodcastEpisode) {
        val previous = continueEpisodes ?: return
        continueEpisodes = previous.filterNot { it.id == episode.id }
        scope.launch {
            runCatching { music.dismissPodcastProgress(episode.id) }
                .onFailure {
                    continueEpisodes = previous
                    toast(it.message ?: s.podcastsLoadError)
                }
        }
    }

    LaunchedEffect(Unit) { loadHome(false) }
    LaunchedEffect(tab) {
        when (tab) {
            1 -> loadFavorites(false)
            2 -> loadContinue(false)
        }
    }
    LaunchedEffect(query) {
        val q = query.trim()
        if (q.length < 2) {
            results = null
            searching = false
            searchError = null
            return@LaunchedEffect
        }
        searching = true
        delay(350)
        runCatching { music.podcastsSearch(q) }
            .onSuccess { results = it; searchError = null }
            .onFailure { searchError = it.message ?: s.podcastsLoadError }
        searching = false
    }

    Column(Modifier.fillMaxSize()) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(start = 16.dp, end = 8.dp, top = 12.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                s.rootTabPodcasts,
                style = MaterialTheme.typography.headlineSmall,
                modifier = Modifier.weight(1f),
            )
            if (tab == 0) {
                IconButton(onClick = {
                    scope.launch {
                        val q = query.trim()
                        if (q.length >= 2) {
                            runCatching { music.podcastsSearch(q, force = true) }
                                .onSuccess { results = it }
                                .onFailure { searchError = it.message ?: s.podcastsLoadError }
                        } else {
                            loadHome(true)
                        }
                    }
                }) { Icon(Icons.Rounded.Refresh, contentDescription = s.commonRefresh) }
            }
        }
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            NaviChip(tab == 0, s.rootTabPodcasts, { tab = 0 })
            NaviChip(tab == 1, s.podcastsTabFavorites, { tab = 1 })
            NaviChip(tab == 2, s.podcastsTabContinue, { tab = 2 })
        }

        when (tab) {
            0 -> AllPodcastsTab(
                query = query,
                onQueryChange = { query = it },
                home = home,
                loading = homeLoading,
                error = homeError ?: searchError,
                results = results,
                searching = searching,
                onRetry = { scope.launch { loadHome(true) } },
                onShow = { navController.navigate("podcast/$it") },
            )
            1 -> FavoritesTab(
                favorites = favorites,
                loading = favoritesLoading,
                error = favoritesError,
                onRetry = { scope.launch { loadFavorites(true) } },
                onShow = { navController.navigate("podcast/$it") },
                onEpisode = ::playEpisode,
            )
            2 -> ContinueTab(
                episodes = continueEpisodes,
                loading = continueLoading,
                error = continueError,
                onRetry = { scope.launch { loadContinue(true) } },
                onEpisode = ::playEpisode,
                onRemove = ::removeFromContinue,
            )
        }
    }
}

@Composable
private fun AllPodcastsTab(
    query: String,
    onQueryChange: (String) -> Unit,
    home: PodcastHome?,
    loading: Boolean,
    error: String?,
    results: List<PodcastShow>?,
    searching: Boolean,
    onRetry: () -> Unit,
    onShow: (String) -> Unit,
) {
    val s = LocalStrings.current
    Column(Modifier.fillMaxSize()) {
        PillSearchField(
            value = query,
            onValueChange = onQueryChange,
            placeholder = s.podcastsSearchHint,
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
        )
        when {
            searching && results == null -> CenterProgress()
            error != null && home == null && results == null -> ErrorBox(error, s.commonRetry, onRetry)
            results != null && results.isEmpty() && !searching -> EmptyBox(s.podcastsSearchEmpty)
            results != null -> LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(bottom = 96.dp),
            ) {
                items(results, key = { it.id }) { show ->
                    ShowRow(show, { onShow(show.id) })
                }
            }
            loading && home == null -> CenterProgress()
            home == null -> ErrorBox(error ?: s.podcastsLoadError, s.commonRetry, onRetry)
            else -> LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(top = 4.dp, bottom = 96.dp),
            ) {
                home.shelves.forEach { shelf ->
                    item(key = "shelf-${shelf.key}") {
                        Text(
                            shelf.title,
                            style = MaterialTheme.typography.titleMedium,
                            modifier = Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
                        )
                    }
                    item(key = "row-${shelf.key}") {
                        LazyRow(
                            contentPadding = PaddingValues(horizontal = 16.dp),
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                        ) {
                            items(shelf.shows, key = { "${shelf.key}-${it.id}" }) { show ->
                                ShowTile(show, { onShow(show.id) })
                            }
                        }
                    }
                }
                if (error != null) {
                    item(key = "stale") {
                        TextButton(onClick = onRetry, modifier = Modifier.padding(16.dp)) {
                            Text(s.commonRetry)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun FavoritesTab(
    favorites: PodcastFavorites?,
    loading: Boolean,
    error: String?,
    onRetry: () -> Unit,
    onShow: (String) -> Unit,
    onEpisode: (PodcastEpisode) -> Unit,
) {
    val s = LocalStrings.current
    when {
        loading && favorites == null -> CenterProgress()
        error != null && favorites == null -> ErrorBox(error, s.commonRetry, onRetry)
        favorites == null -> EmptyBox(s.podcastsFavoritesEmpty)
        else -> LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(top = 8.dp, bottom = 96.dp),
        ) {
            if (favorites.newEpisodes.isNotEmpty()) {
                item(key = "new-header") {
                    Text(
                        s.podcastsNewEpisodes,
                        style = MaterialTheme.typography.titleMedium,
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
                    )
                }
                items(favorites.newEpisodes, key = { "new-${it.id}" }) { ep ->
                    EpisodeRow(
                        ep,
                        showTitle = ep.showTitle ?: favorites.shows.firstOrNull { it.id == ep.showId }?.title,
                        onClick = { onEpisode(ep) },
                    )
                }
            }
            if (favorites.shows.isNotEmpty()) {
                item(key = "shows-header") {
                    Text(
                        s.podcastsTabFavorites,
                        style = MaterialTheme.typography.titleMedium,
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
                    )
                }
                items(favorites.shows, key = { it.id }) { show ->
                    ShowRow(show, { onShow(show.id) })
                }
            }
            if (favorites.newEpisodes.isEmpty() && favorites.shows.isEmpty()) {
                item(key = "empty") {
                    EmptyBox(s.podcastsFavoritesEmpty)
                }
            }
        }
    }
}

@Composable
private fun ContinueTab(
    episodes: List<PodcastEpisode>?,
    loading: Boolean,
    error: String?,
    onRetry: () -> Unit,
    onEpisode: (PodcastEpisode) -> Unit,
    onRemove: (PodcastEpisode) -> Unit,
) {
    val s = LocalStrings.current
    when {
        loading && episodes == null -> CenterProgress()
        error != null && episodes == null -> ErrorBox(error, s.commonRetry, onRetry)
        episodes == null || episodes.isEmpty() -> EmptyBox(s.podcastsContinueEmpty)
        else -> LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(top = 8.dp, bottom = 96.dp),
        ) {
            items(episodes, key = { it.id }) { ep ->
                EpisodeRow(
                    ep,
                    showTitle = ep.showTitle,
                    onClick = { onEpisode(ep) },
                    onRemove = { onRemove(ep) },
                )
            }
        }
    }
}

private const val PODCAST_EPISODES_PAGE_SIZE = 50

@Composable
fun PodcastShowScreen(navController: NavHostController, showId: String) {
    val s = LocalStrings.current
    val container = LocalAppContainer.current
    val music = container.music
    val player = container.player
    val toast = rememberToaster()
    val scope = rememberCoroutineScope()
    var detail by remember { mutableStateOf<PodcastShowDetail?>(null) }
    var loading by remember { mutableStateOf(true) }
    var loadingMore by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var busyFavorite by remember { mutableStateOf(false) }

    suspend fun load(force: Boolean) {
        loading = true
        error = null
        runCatching {
            music.podcastShow(
                showId,
                force = force,
                limit = PODCAST_EPISODES_PAGE_SIZE,
                offset = 0,
            )
        }
            .onSuccess { detail = it; error = null }
            .onFailure { error = it.message ?: s.podcastsLoadError }
        loading = false
    }

    fun loadMore() {
        val current = detail ?: return
        if (loadingMore || !current.hasMore) return
        loadingMore = true
        scope.launch {
            runCatching {
                music.podcastShow(
                    showId,
                    force = false,
                    limit = PODCAST_EPISODES_PAGE_SIZE,
                    offset = current.episodes.size,
                )
            }.onSuccess { page ->
                val latest = detail ?: current
                val merged = (latest.episodes + page.episodes).distinctBy { it.id }
                detail = latest.copy(
                    episodes = merged,
                    episodesTotal = page.episodesTotal.takeIf { it > 0 } ?: merged.size,
                    hasMore = page.hasMore,
                    refreshError = page.refreshError ?: latest.refreshError,
                )
            }.onFailure { toast(it.message ?: s.podcastsLoadError) }
            loadingMore = false
        }
    }

    LaunchedEffect(showId) { load(false) }

    fun toggleFavorite() {
        val current = detail ?: return
        if (busyFavorite) return
        busyFavorite = true
        scope.launch {
            runCatching { music.setPodcastFavorite(current.show.id, !current.show.isFavorite) }
                .onSuccess { value ->
                    detail = detail?.copy(show = detail!!.show.copy(isFavorite = value))
                }
                .onFailure { toast(it.message ?: s.podcastsLoadError) }
            busyFavorite = false
        }
    }

    fun playEpisode(episode: PodcastEpisode) {
        val current = detail ?: return
        scope.launch {
            // Очередь должна идти по всем выпускам шоу, а не только по загруженной
            // странице списка: догружаем полный список перед запуском.
            val full = if (current.hasMore) {
                runCatching {
                    music.podcastShow(showId, force = false, limit = 500, offset = 0)
                }.getOrNull()
            } else {
                null
            }
            val episodes = full?.episodes?.takeIf { it.isNotEmpty() } ?: current.episodes
            val pair = podcastQueue(episodes, episode.id, current.show)
            if (pair == null) {
                toast(s.podcastsPlaybackError)
                return@launch
            }
            player.play(
                songs = pair.first,
                startIndex = pair.second,
                context = PlaybackContext.Podcast(current.show.id),
                contextLabel = current.show.title,
                startPositionMs = podcastResumePositionMs(episode.positionMs, episode.durationMs),
            )
        }
    }

    Column(Modifier.fillMaxSize()) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(start = 4.dp, end = 8.dp, top = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            IconButton(onClick = { navController.popBackStack() }) {
                Icon(Icons.AutoMirrored.Rounded.ArrowBack, contentDescription = s.commonBack)
            }
            Text(
                detail?.show?.title ?: s.rootTabPodcasts,
                style = MaterialTheme.typography.titleLarge,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            IconButton(onClick = { scope.launch { load(true) } }) {
                Icon(Icons.Rounded.Refresh, contentDescription = s.commonRefresh)
            }
        }
        val loadError = error
        when {
            loading && detail == null -> CenterProgress()
            loadError != null && detail == null -> ErrorBox(loadError, s.commonRetry) {
                scope.launch { load(true) }
            }
            detail == null -> EmptyBox(s.podcastsLoadError)
            else -> {
                val currentDetail = detail!!
                val show = currentDetail.show
                LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(bottom = 96.dp),
                ) {
                    item(key = "header") {
                        Column(Modifier.fillMaxWidth().padding(16.dp)) {
                            Row(verticalAlignment = Alignment.Top) {
                                Artwork(show.id, Modifier.size(128.dp), sizePx = 600)
                                Spacer(Modifier.width(14.dp))
                                Column(Modifier.weight(1f)) {
                                    Text(show.title, style = MaterialTheme.typography.titleLarge)
                                    show.author?.takeIf { it.isNotBlank() }?.let {
                                        Text(
                                            it,
                                            style = MaterialTheme.typography.bodyMedium,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            modifier = Modifier.padding(top = 4.dp),
                                        )
                                    }
                                    Row(
                                        verticalAlignment = Alignment.CenterVertically,
                                        modifier = Modifier.padding(top = 10.dp),
                                    ) {
                                        IconButton(
                                            onClick = ::toggleFavorite,
                                            enabled = !busyFavorite,
                                        ) {
                                            Icon(
                                                if (show.isFavorite) Icons.Rounded.Favorite
                                                else Icons.Rounded.FavoriteBorder,
                                                contentDescription = if (show.isFavorite)
                                                    s.podcastsRemoveFavorite else s.podcastsAddFavorite,
                                                tint = if (show.isFavorite) MaterialTheme.colorScheme.primary
                                                else MaterialTheme.colorScheme.onSurfaceVariant,
                                            )
                                        }
                                        Text(
                                            if (show.isFavorite) s.podcastsRemoveFavorite
                                            else s.podcastsAddFavorite,
                                            style = MaterialTheme.typography.labelLarge,
                                        )
                                    }
                                }
                            }
                            show.description?.takeIf { it.isNotBlank() }?.let {
                                Text(
                                    it,
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    modifier = Modifier.padding(top = 12.dp),
                                )
                            }
                            detail?.refreshError?.takeIf { it.isNotBlank() }?.let {
                                Text(
                                    it,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.error,
                                    modifier = Modifier.padding(top = 8.dp),
                                )
                            }
                        }
                    }
                    if (currentDetail.episodes.isEmpty()) {
                        item(key = "empty") { EmptyBox(s.podcastsContinueEmpty) }
                    } else {
                        items(currentDetail.episodes, key = { it.id }) { ep ->
                            EpisodeRow(ep, showTitle = null, onClick = { playEpisode(ep) })
                        }
                    }
                    if (currentDetail.hasMore) {
                        item(key = "load-more") {
                            Box(
                                modifier = Modifier.fillMaxWidth().padding(16.dp),
                                contentAlignment = Alignment.Center,
                            ) {
                                if (loadingMore) {
                                    CircularProgressIndicator(Modifier.size(28.dp))
                                } else {
                                    val remaining = (currentDetail.episodesTotal - currentDetail.episodes.size)
                                        .coerceAtLeast(0)
                                    TextButton(onClick = { loadMore() }) {
                                        Text(
                                            if (remaining > 0) {
                                                "${s.podcastsLoadMore} ($remaining)"
                                            } else {
                                                s.podcastsLoadMore
                                            }
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ShowTile(show: PodcastShow, onClick: () -> Unit) {
    Column(
        modifier = Modifier.width(132.dp).clickable(onClick = onClick),
    ) {
        Artwork(show.id, Modifier.size(132.dp), sizePx = 400)
        Text(
            show.title,
            style = MaterialTheme.typography.bodyMedium,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(top = 6.dp),
        )
        show.author?.takeIf { it.isNotBlank() }?.let {
            Text(
                it,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@Composable
private fun ShowRow(show: PodcastShow, onClick: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick)
            .padding(horizontal = 16.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Artwork(show.id, Modifier.size(56.dp), sizePx = 200)
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(
                show.title,
                style = MaterialTheme.typography.bodyLarge,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            show.author?.takeIf { it.isNotBlank() }?.let {
                Text(
                    it,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                )
            }
        }
    }
}

private fun formatPodcastDate(iso: String?): String? {
    val raw = iso?.trim().orEmpty()
    if (raw.length < 10) return null
    val year = raw.substring(0, 4)
    val month = raw.substring(5, 7)
    val day = raw.substring(8, 10)
    if (!year.all { it.isDigit() } || !month.all { it.isDigit() } || !day.all { it.isDigit() }) {
        return null
    }
    return "$day.$month.$year"
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun EpisodeRow(
    episode: PodcastEpisode,
    showTitle: String?,
    onClick: () -> Unit,
    onRemove: (() -> Unit)? = null,
) {
    val s = LocalStrings.current
    var menuExpanded by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth()) {
        Box {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .combinedClickable(
                        onClick = onClick,
                        onLongClick = { if (onRemove != null) menuExpanded = true },
                    )
                    .padding(horizontal = 16.dp, vertical = 12.dp),
            ) {
                showTitle?.takeIf { it.isNotBlank() }?.let {
                    Text(
                        it,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    episode.episodeNumber?.let { number ->
                        Text(
                            "№ $number",
                            style = MaterialTheme.typography.labelLarge,
                            color = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.padding(end = 8.dp),
                        )
                    }
                    Text(
                        episode.title,
                        style = MaterialTheme.typography.bodyLarge,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    if (episode.played) {
                        Spacer(Modifier.width(8.dp))
                        Icon(
                            Icons.Rounded.CheckCircle,
                            contentDescription = s.podcastsPlayed,
                            tint = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.size(18.dp),
                        )
                        Spacer(Modifier.width(4.dp))
                        Text(
                            s.podcastsPlayed,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.primary,
                        )
                    }
                    if (onRemove != null && !supportsPullToRefresh) {
                        Spacer(Modifier.width(4.dp))
                        IconButton(
                            onClick = onRemove,
                            modifier = Modifier.size(36.dp),
                        ) {
                            Icon(
                                Icons.Rounded.Close,
                                contentDescription = s.podcastsRemoveFromContinue,
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(20.dp),
                            )
                        }
                    }
                }
                val durationSeconds = episode.duration?.takeIf { it > 0 }
                    ?: (episode.durationMs / 1000).toInt().takeIf { it > 0 }
                val meta = listOfNotNull(
                    formatPodcastDate(episode.publishedAt),
                    durationSeconds?.let { formatDuration(it) },
                ).joinToString(" · ")
                if (meta.isNotBlank()) {
                    Text(
                        meta,
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(top = 4.dp),
                    )
                }
                if (episode.inProgress && !episode.played && episode.durationMs > 0) {
                    LinearProgressIndicator(
                        progress = { podcastProgressFraction(episode.positionMs, episode.durationMs) },
                        modifier = Modifier.fillMaxWidth().padding(top = 8.dp),
                    )
                }
            }
            if (onRemove != null) {
                DropdownMenu(
                    expanded = menuExpanded,
                    onDismissRequest = { menuExpanded = false },
                ) {
                    DropdownMenuItem(
                        text = { Text(s.podcastsRemoveFromContinue) },
                        onClick = {
                            menuExpanded = false
                            onRemove()
                        },
                    )
                }
            }
        }
        HorizontalDivider(
            modifier = Modifier.padding(horizontal = 16.dp),
            color = MaterialTheme.colorScheme.outlineVariant,
        )
    }
}

@Composable
private fun CenterProgress() {
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        CircularProgressIndicator()
    }
}

@Composable
private fun EmptyBox(text: String) {
    Box(Modifier.fillMaxSize().padding(24.dp), contentAlignment = Alignment.Center) {
        Text(text, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
private fun ErrorBox(text: String, retryLabel: String, onRetry: () -> Unit) {
    Column(
        Modifier.fillMaxSize().padding(24.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(text, style = MaterialTheme.typography.bodyMedium)
        Spacer(Modifier.height(8.dp))
        TextButton(onClick = onRetry) { Text(retryLabel) }
    }
}
