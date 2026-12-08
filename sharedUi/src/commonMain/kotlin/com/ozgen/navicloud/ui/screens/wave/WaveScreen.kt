package com.ozgen.navicloud.ui.screens.wave

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import androidx.navigation.NavController
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.core.model.Wave
import com.ozgen.navicloud.core.model.WaveNote
import com.ozgen.navicloud.core.model.WaveSeed
import com.ozgen.navicloud.core.model.waveNote
import com.ozgen.navicloud.data.MixResult
import com.ozgen.navicloud.data.MusicRepository
import com.ozgen.navicloud.data.WAVE_WARM_AHEAD
import com.ozgen.navicloud.i18n.Strings
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.playback.PlayerController
import com.ozgen.navicloud.ui.components.GhostCard
import com.ozgen.navicloud.ui.components.MixHeroCard
import com.ozgen.navicloud.ui.components.MixHeroStrip
import com.ozgen.navicloud.ui.components.NaviRefreshBox
import com.ozgen.navicloud.ui.components.WaveCard
import com.ozgen.navicloud.ui.containerViewModel
import com.ozgen.navicloud.ui.i18n.LocalStrings
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

data class WaveUiState(
    val wave: List<Song> = emptyList(),
    val seed: WaveSeed? = null,
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    // «Микс дня» переехал с главной: он собран из тех же вкусов, что и волна,
    // и открывается с того же экрана.
    val mix: List<Song> = emptyList(),
    val mixLoading: Boolean = true,
    val mixPlaylistId: String? = null,
)

/** Отдельный экран «Волна»: свой пакет, не зависит от загрузки главной. */
class WaveViewModel(
    private val repo: MusicRepository,
    private val player: PlayerController,
) : ViewModel() {
    private val _state = MutableStateFlow(WaveUiState())
    val state: StateFlow<WaveUiState> = _state

    init {
        load(force = false)
        loadMix()
    }

    fun refresh() {
        load(force = true)
        // Микс — дневной кадэнс и при обновлении не пересобирается, но упавшую
        // загрузку повторяем: иначе пустая карточка висит до перезапуска.
        if (_state.value.mix.isEmpty()) loadMix()
    }

    private fun load(force: Boolean) {
        viewModelScope.launch {
            _state.update { it.copy(loading = it.wave.isEmpty() && !force, refreshing = force) }
            val fetched = runCatching { repo.wave(force = force) }.getOrElse { Wave() }
            _state.update {
                it.copy(
                    wave = fetched.songs.ifEmpty { it.wave },
                    seed = if (fetched.songs.isEmpty()) it.seed else fetched.seed,
                    loading = false,
                    refreshing = false,
                )
            }
            val head = fetched.songs.take(WAVE_WARM_AHEAD).map { s -> s.id }
            if (head.isNotEmpty()) viewModelScope.launch { repo.warm(head) }
        }
    }

    /**
     * «Микс дня» грузится независимо от волны. Материализация серверного
     * плейлиста висит здесь, а не на главной: пока «Волну» не открыли, плейлист
     * никому не нужен.
     */
    private fun loadMix() {
        viewModelScope.launch {
            val songs = runCatching { repo.naviCloudMix() }.getOrDefault(emptyList())
            _state.update {
                it.copy(
                    mix = songs,
                    mixLoading = false,
                    mixPlaylistId = runCatching { repo.naviCloudMixPlaylistId() }.getOrNull(),
                )
            }
            val result = runCatching { repo.materializeNaviCloudMix() }.getOrDefault(MixResult.FAILED)
            if (result == MixResult.WRITTEN) {
                _state.update {
                    it.copy(mixPlaylistId = runCatching { repo.naviCloudMixPlaylistId() }.getOrNull())
                }
            }
        }
    }

    fun playMix(label: String) {
        val songs = _state.value.mix
        if (songs.isEmpty()) return
        player.play(
            songs,
            context = _state.value.mixPlaylistId?.let { PlaybackContext.Playlist(it) },
            contextLabel = label,
        )
    }

    fun play(index: Int, label: String) {
        val songs = _state.value.wave
        if (songs.isEmpty()) return
        val start = index.coerceIn(0, songs.lastIndex)
        player.play(
            songs,
            startIndex = start,
            context = PlaybackContext.Wave(songs[start].artistId),
            contextLabel = label,
        )
    }
}

private fun waveNoteText(seed: WaveSeed?, strings: Strings): String? =
    when (val note = waveNote(seed)) {
        is WaveNote.Tags -> note.tags.joinToString(", ")
        WaveNote.ChartHint -> strings.homeWaveChartHint
        WaveNote.None -> null
    }

@Composable
fun WaveScreen(
    navController: NavController,
    vm: WaveViewModel = containerViewModel { WaveViewModel(it.music, it.player) },
) {
    val state by vm.state.collectAsStateWithLifecycle()
    val strings = LocalStrings.current

    NaviRefreshBox(
        isRefreshing = state.refreshing,
        onRefresh = { vm.refresh() },
        modifier = Modifier.fillMaxSize(),
    ) {
        Column(Modifier.fillMaxSize().padding(top = 16.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    strings.homeWaveSection,
                    style = MaterialTheme.typography.headlineSmall,
                    modifier = Modifier.weight(1f),
                )
                TextButton(onClick = { vm.refresh() }, enabled = !state.refreshing) {
                    Text(strings.commonRefresh)
                }
            }
            // «Микс дня» — та же подборка, что раньше стояла на главной, но
            // рядом с волной: обе строятся из вкусов человека.
            if (state.mixLoading || state.mix.isNotEmpty()) {
                BoxWithConstraints(
                    Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
                ) {
                    val wide = maxWidth >= 600.dp
                    when {
                        state.mix.isEmpty() && wide ->
                            GhostCard(Modifier.fillMaxWidth().height(92.dp), RoundedCornerShape(16.dp))
                        state.mix.isEmpty() ->
                            GhostCard(Modifier.fillMaxWidth().aspectRatio(1.9f), RoundedCornerShape(16.dp))
                        wide -> MixHeroStrip(
                            songs = state.mix,
                            onPlay = { vm.playMix(strings.homeMixTitle) },
                            onOpen = state.mixPlaylistId?.let { id -> { navController.navigate("playlist/$id") } },
                            modifier = Modifier.fillMaxWidth(),
                        )
                        else -> MixHeroCard(
                            songs = state.mix,
                            onPlay = { vm.playMix(strings.homeMixTitle) },
                            onBadgeClick = state.mixPlaylistId?.let { id -> { navController.navigate("playlist/$id") } },
                            modifier = Modifier.fillMaxWidth().aspectRatio(1.9f),
                        )
                    }
                }
            }
            waveNoteText(state.seed, strings)?.let { note ->
                Text(
                    text = note,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(horizontal = 16.dp),
                )
            }
            Spacer(Modifier.height(12.dp))
            LazyVerticalGrid(
                columns = GridCells.Adaptive(160.dp),
                modifier = Modifier.fillMaxWidth().weight(1f),
                contentPadding = PaddingValues(horizontal = 16.dp, vertical = 4.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                if (state.loading && state.wave.isEmpty()) {
                    items(8) { GhostCard(Modifier.fillMaxWidth().aspectRatio(1f)) }
                } else {
                    items(state.wave.size, key = { state.wave[it].id }) { j ->
                        WaveCard(
                            song = state.wave[j],
                            onClick = { vm.play(j, strings.homeWaveSection) },
                            modifier = Modifier.fillMaxWidth().aspectRatio(1f),
                        )
                    }
                }
            }
        }
    }
}
