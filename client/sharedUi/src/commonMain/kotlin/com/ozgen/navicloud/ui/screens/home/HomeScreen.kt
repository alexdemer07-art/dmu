package com.ozgen.navicloud.ui.screens.home

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Search
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import androidx.navigation.NavController
import com.ozgen.navicloud.core.model.HomeShelf
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.MusicRepository
import com.ozgen.navicloud.data.homeShelfPlaybackContext
import com.ozgen.navicloud.data.homeShelfTitle
import com.ozgen.navicloud.i18n.Strings
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.playback.PlayerController
import com.ozgen.navicloud.ui.components.Artwork
import com.ozgen.navicloud.ui.components.GhostCard
import com.ozgen.navicloud.ui.components.NaviRefreshBox
import com.ozgen.navicloud.ui.containerViewModel
import com.ozgen.navicloud.ui.i18n.LocalStrings
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.util.Calendar

data class HomeUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val shelves: List<HomeShelf> = emptyList(),
    val error: String? = null,
    val notice: String? = null,
    val subgenreLoading: String? = null,
)

class HomeViewModel(
    private val repo: MusicRepository,
    val player: PlayerController,
) : ViewModel() {
    private val _state = MutableStateFlow(HomeUiState())
    val state: StateFlow<HomeUiState> = _state

    init {
        load(force = false)
    }

    fun refresh() {
        load(force = true)
    }

    private fun load(force: Boolean) {
        viewModelScope.launch {
            val initial = _state.value.shelves.isEmpty()
            _state.update {
                it.copy(
                    loading = initial && !force,
                    refreshing = force,
                    error = null,
                    notice = null,
                )
            }
            runCatching { repo.home(force) }
                .onSuccess { shelves ->
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            shelves = shelves,
                            error = null,
                            notice = null,
                        )
                    }
                }
                .onFailure { failure ->
                    _state.update {
                        it.copy(
                            loading = false,
                            refreshing = false,
                            error = if (it.shelves.isEmpty()) failure.message else it.error,
                        )
                    }
                }
        }
    }

    fun playShelf(shelf: HomeShelf, index: Int, label: String) {
        if (shelf.songs.isEmpty()) return
        _state.update { it.copy(notice = null) }
        player.play(
            shelf.songs,
            startIndex = index.coerceIn(0, shelf.songs.lastIndex),
            context = homeShelfPlaybackContext(shelf),
            contextLabel = label,
        )
    }

    /** Чип поджанра: свежий кусок волны именно этого листа; пустой ответ не трогает плеер. */
    fun playSubgenre(subgenre: String, emptyMessage: String) {
        if (_state.value.subgenreLoading != null) return
        viewModelScope.launch {
            _state.update { it.copy(notice = null, subgenreLoading = subgenre) }
            val wave = runCatching { repo.waveChunk(subgenre = subgenre) }.getOrNull()
            val songs = wave?.songs.orEmpty()
            if (songs.isEmpty()) {
                _state.update { it.copy(subgenreLoading = null, notice = emptyMessage) }
                return@launch
            }
            _state.update { it.copy(subgenreLoading = null) }
            player.play(
                songs,
                startIndex = 0,
                context = PlaybackContext.Wave(subgenre = subgenre),
                contextLabel = subgenre,
            )
        }
    }

    fun clearNotice() {
        _state.update { it.copy(notice = null) }
    }
}

private fun greeting(s: Strings): String = when (Calendar.getInstance().get(Calendar.HOUR_OF_DAY)) {
    in 5..11 -> s.homeGreetingMorning
    in 12..17 -> s.homeGreetingAfternoon
    else -> s.homeGreetingEvening
}

@Composable
private fun HomeTrackCard(song: Song, onClick: () -> Unit, modifier: Modifier = Modifier) {
    Column(
        modifier = modifier
            .width(150.dp)
            .clickable(onClick = onClick),
    ) {
        Artwork(
            song.coverArt,
            sizePx = 300,
            cornerRadius = 12.dp,
            modifier = Modifier.size(150.dp).aspectRatio(1f),
        )
        Text(
            song.title,
            style = MaterialTheme.typography.titleSmall,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(top = 6.dp),
        )
        Text(
            listOfNotNull(song.artist, song.album).joinToString(" • "),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun HomeSkeleton() {
    Column(Modifier.fillMaxSize().padding(horizontal = 16.dp, vertical = 16.dp)) {
        GhostCard(Modifier.width(190.dp).height(28.dp), RoundedCornerShape(8.dp))
        GhostCard(
            Modifier.fillMaxWidth().height(44.dp).padding(top = 12.dp),
            RoundedCornerShape(24.dp),
        )
        repeat(3) {
            GhostCard(
                Modifier.width(170.dp).height(22.dp).padding(top = 20.dp),
                RoundedCornerShape(8.dp),
            )
            Row(
                Modifier.fillMaxWidth().padding(top = 10.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                repeat(3) {
                    Column(Modifier.width(150.dp)) {
                        GhostCard(Modifier.size(150.dp))
                        GhostCard(
                            Modifier.fillMaxWidth().height(14.dp).padding(top = 8.dp),
                            RoundedCornerShape(6.dp),
                        )
                    }
                }
            }
        }
    }
}

@Composable
fun HomeScreen(
    navController: NavController,
    vm: HomeViewModel = containerViewModel { HomeViewModel(it.music, it.player) },
) {
    val state by vm.state.collectAsStateWithLifecycle()
    val strings = LocalStrings.current
    LaunchedEffect(state.notice) {
        if (state.notice != null) {
            delay(5000)
            vm.clearNotice()
        }
    }

    when {
        state.loading && state.shelves.isEmpty() -> HomeSkeleton()
        state.error != null && state.shelves.isEmpty() -> Box(
            Modifier.fillMaxSize(),
            contentAlignment = Alignment.Center,
        ) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text(state.error!!, color = MaterialTheme.colorScheme.error)
                TextButton(onClick = { vm.refresh() }) { Text(strings.commonRetry) }
            }
        }
        else -> Box(Modifier.fillMaxSize()) {
            NaviRefreshBox(
                isRefreshing = state.refreshing,
                onRefresh = { vm.refresh() },
                modifier = Modifier.fillMaxSize(),
            ) {
                LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(bottom = 16.dp),
                ) {
                item(key = "greeting") {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 16.dp, vertical = 16.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            greeting(strings),
                            style = MaterialTheme.typography.headlineMedium,
                            modifier = Modifier.weight(1f),
                        )
                        IconButton(onClick = { vm.refresh() }, enabled = !state.refreshing) {
                            Icon(
                                Icons.Rounded.Refresh,
                                contentDescription = strings.commonRefresh,
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        IconButton(onClick = { navController.navigate("servers") }) {
                            Icon(
                                Icons.Rounded.Settings,
                                contentDescription = strings.commonSettings,
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
                item(key = "search-bar") {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 16.dp, vertical = 4.dp)
                            .clip(RoundedCornerShape(24.dp))
                            .background(MaterialTheme.colorScheme.surfaceContainerHigh)
                            .clickable { navController.navigate("search") }
                            .padding(horizontal = 16.dp, vertical = 12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Icon(
                            Icons.Rounded.Search,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Text(
                            strings.searchHint,
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                if (state.shelves.isEmpty()) {
                    item(key = "empty") {
                        Text(
                            strings.homeEmpty,
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(horizontal = 16.dp, vertical = 24.dp),
                        )
                    }
                }
                items(state.shelves.size, key = { state.shelves[it].key }) { i ->
                    val shelf = state.shelves[i]
                    val title = homeShelfTitle(shelf, strings)
                    Column(Modifier.padding(top = 12.dp, bottom = 8.dp)) {
                        Text(
                            title,
                            style = MaterialTheme.typography.titleLarge,
                            modifier = Modifier
                                .padding(horizontal = 16.dp, vertical = 8.dp)
                                .then(
                                    if (shelf.kind == "genre") {
                                        Modifier.clickable { vm.playShelf(shelf, 0, title) }
                                    } else {
                                        Modifier
                                    }
                                ),
                        )
                        if (shelf.kind == "genre" && shelf.subgenres.isNotEmpty()) {
                            LazyRow(
                                contentPadding = PaddingValues(horizontal = 16.dp),
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                modifier = Modifier.padding(bottom = 4.dp),
                            ) {
                                items(
                                    shelf.subgenres.size,
                                    key = { "${shelf.key}-sub-${shelf.subgenres[it]}" },
                                ) { k ->
                                    val subgenre = shelf.subgenres[k]
                                    val loading = state.subgenreLoading == subgenre
                                    Text(
                                        subgenre,
                                        style = MaterialTheme.typography.labelLarge,
                                        color = if (loading) {
                                            MaterialTheme.colorScheme.onPrimary
                                        } else {
                                            MaterialTheme.colorScheme.onSurface
                                        },
                                        modifier = Modifier
                                            .clip(RoundedCornerShape(16.dp))
                                            .background(
                                                if (loading) {
                                                    MaterialTheme.colorScheme.primary
                                                } else {
                                                    MaterialTheme.colorScheme.surfaceContainerHigh
                                                }
                                            )
                                            .clickable(enabled = state.subgenreLoading == null) {
                                                vm.playSubgenre(subgenre, strings.homeSubgenreEmpty)
                                            }
                                            .padding(horizontal = 12.dp, vertical = 6.dp),
                                    )
                                }
                            }
                        }
                        LazyRow(
                            contentPadding = PaddingValues(horizontal = 16.dp),
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                        ) {
                            items(shelf.songs.size, key = { "${shelf.key}-${shelf.songs[it].id}" }) { j ->
                                val song = shelf.songs[j]
                                HomeTrackCard(
                                    song = song,
                                    onClick = { vm.playShelf(shelf, j, title) },
                                )
                            }
                        }
                    }
                }
                }
            }
            state.notice?.let { notice ->
                Surface(
                    modifier = Modifier
                        .align(Alignment.BottomCenter)
                        .padding(horizontal = 24.dp, vertical = 24.dp),
                    shape = RoundedCornerShape(20.dp),
                    color = MaterialTheme.colorScheme.inverseSurface,
                    contentColor = MaterialTheme.colorScheme.inverseOnSurface,
                    shadowElevation = 6.dp,
                ) {
                    Text(
                        notice,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
                    )
                }
            }
        }
    }
}
