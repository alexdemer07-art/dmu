package com.ozgen.navicloud.ui.screens.search

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.History
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import androidx.navigation.NavController
import com.ozgen.navicloud.core.model.SearchResult
import com.ozgen.navicloud.data.MusicRepository
import com.ozgen.navicloud.data.RecentSearchesStore
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.playback.PlayerController
import com.ozgen.navicloud.ui.components.ArtistCard
import com.ozgen.navicloud.ui.components.PillSearchField
import com.ozgen.navicloud.ui.components.SongItem
import com.ozgen.navicloud.ui.containerViewModel
import com.ozgen.navicloud.ui.i18n.LocalStrings
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch

data class SearchUiState(
    val query: String = "",
    val searching: Boolean = false,
    val result: SearchResult? = null,
    val failed: Boolean = false,
)

private data class SearchUpdate(
    val searching: Boolean,
    val result: SearchResult?,
    val failed: Boolean = false,
)

@OptIn(ExperimentalCoroutinesApi::class)
class SearchViewModel(
    private val repo: MusicRepository,
    private val recents: RecentSearchesStore,
    val player: PlayerController,
) : ViewModel() {
    private val queryFlow = MutableStateFlow("")
    private val _state = MutableStateFlow(SearchUiState())
    val state: StateFlow<SearchUiState> = _state

    val recentSearches: StateFlow<List<String>> = recents.recents
        .stateIn(viewModelScope, SharingStarted.Eagerly, emptyList())

    init {
        viewModelScope.launch {
            queryFlow
                .flatMapLatest { raw ->
                    val q = raw.trim()
                    if (q.length < 2) {
                        flowOf(SearchUpdate(searching = false, result = null))
                    } else {
                        flow {
                            // Призрак виден сразу: ввод и пауза debounce — тоже поиск.
                            emit(SearchUpdate(searching = true, result = null))
                            delay(350)
                            val found = runCatching { repo.search(q) }
                            emit(
                                SearchUpdate(
                                    searching = false,
                                    result = found.getOrNull(),
                                    failed = found.isFailure,
                                )
                            )
                            delay(300)
                            found.getOrNull()?.let { repo.warmVisible(it.songs) }
                        }
                    }
                }
                .collect { update ->
                    _state.value = _state.value.copy(
                        searching = update.searching,
                        result = update.result,
                        failed = update.failed,
                    )
                }
        }
    }

    fun clearRecents() {
        viewModelScope.launch { recents.clear() }
    }

    /** Yalnız kullanıcı bir SONUCA tıklayınca çağrılır — yazmak kayıt etmez. */
    fun recordSearch() {
        val q = _state.value.query.trim()
        if (q.length >= 2) viewModelScope.launch { recents.record(q) }
    }

    fun removeRecent(query: String) {
        viewModelScope.launch { recents.remove(query) }
    }

    fun onQueryChange(q: String) {
        _state.value = _state.value.copy(query = q)
        queryFlow.value = q
    }

    /** Повтор после ошибки сети: StateFlow не эмитит то же значение дважды. */
    fun retry() {
        val q = _state.value.query
        queryFlow.value = ""
        queryFlow.value = q
    }
}

@Composable
fun SearchScreen(navController: NavController, vm: SearchViewModel = containerViewModel { SearchViewModel(it.music, it.recents, it.player) }) {
    val state by vm.state.collectAsStateWithLifecycle()
    val result = state.result
    val strings = LocalStrings.current

    Column(Modifier.fillMaxSize()) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(start = 4.dp, top = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            // Экран открывается с главной (вкладки внизу больше нет), поэтому
            // нужен видимый путь назад, а не только системный жест.
            IconButton(onClick = { navController.popBackStack() }) {
                Icon(
                    Icons.AutoMirrored.Rounded.ArrowBack,
                    contentDescription = strings.commonBack,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            PillSearchField(
                value = state.query,
                onValueChange = vm::onQueryChange,
                placeholder = strings.searchHint,
                modifier = Modifier.weight(1f).padding(end = 16.dp, top = 8.dp, bottom = 8.dp),
            )
        }

        if (state.searching) {
            SearchGhost(Modifier.fillMaxSize())
            return@Column
        }

        if (result == null) {
            val recents by vm.recentSearches.collectAsStateWithLifecycle()
            val trimmed = state.query.trim()
            if (trimmed.length == 1) {
                Text(
                    strings.searchMinQuery,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 24.dp, vertical = 32.dp),
                    textAlign = androidx.compose.ui.text.style.TextAlign.Center,
                )
                return@Column
            }
            if (state.failed) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 24.dp, vertical = 32.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    Text(
                        strings.searchFailed,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        textAlign = androidx.compose.ui.text.style.TextAlign.Center,
                    )
                    androidx.compose.material3.TextButton(onClick = { vm.retry() }) {
                        Text(strings.commonRetry)
                    }
                }
                return@Column
            }
            // Recent searches when the query is empty
            if (state.query.isBlank() && recents.isNotEmpty()) {
                LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(vertical = 8.dp)) {
                    item(key = "recents-header") {
                        Row(
                            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                strings.searchRecent,
                                style = MaterialTheme.typography.titleLarge,
                                modifier = Modifier.weight(1f).padding(vertical = 8.dp),
                            )
                            IconButton(onClick = { vm.clearRecents() }) {
                                Icon(
                                    Icons.Rounded.Close,
                                    contentDescription = strings.commonClear,
                                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                    items(recents.size, key = { recents[it] }) { i ->
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clickable { vm.onQueryChange(recents[i]) }
                                .padding(horizontal = 16.dp, vertical = 12.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                        ) {
                            Icon(
                                Icons.Rounded.History,
                                contentDescription = null,
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            Text(
                                recents[i],
                                style = MaterialTheme.typography.bodyLarge,
                                modifier = Modifier.weight(1f),
                            )
                            IconButton(onClick = { vm.removeRecent(recents[i]) }) {
                                Icon(
                                    Icons.Rounded.Close,
                                    contentDescription = strings.searchRemoveRecent,
                                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                }
            }
            return@Column
        }

        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            contentPadding = PaddingValues(top = 8.dp, bottom = 16.dp),
        ) {
            val artists = result.artists
            val songs = result.songs
            if (artists.isNotEmpty()) {
                item(key = "h-artists") { SectionTitle(strings.searchArtists) }
                item(key = "row-artists") {
                    LazyRow(
                        contentPadding = PaddingValues(horizontal = 16.dp),
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        items(artists.size, key = { artists[it].id }) { i ->
                            val artist = artists[i]
                            ArtistCard(artist, onClick = { vm.recordSearch(); navController.navigate("artist/${artist.id}") })
                        }
                    }
                }
            }
            if (songs.isNotEmpty()) {
                item(key = "h-songs") { SectionTitle(strings.searchSongs) }
                items(songs.size, key = { songs[it].id }, contentType = { "song" }) { i ->
                    SongItem(songs[i], onClick = { vm.recordSearch(); vm.player.play(songs, i, context = PlaybackContext.AllSongs) })
                }
            }
        }
    }
}

@Composable
private fun SectionTitle(title: String) {
    Text(
        title,
        style = MaterialTheme.typography.titleLarge,
        modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
    )
}
