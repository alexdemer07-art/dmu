package com.ozgen.navicloud.ui.screens.wave

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.Switch
import androidx.compose.material3.TextButton
import androidx.compose.foundation.selection.toggleable
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.semantics.Role
import com.ozgen.navicloud.ui.LocalAppContainer
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextAlign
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
import com.ozgen.navicloud.data.MusicRepository
import com.ozgen.navicloud.data.WAVE_WARM_AHEAD
import com.ozgen.navicloud.i18n.Strings
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.playback.PlayerController
import com.ozgen.navicloud.playback.shouldAutoStartWave
import com.ozgen.navicloud.playback.shouldExpandPlayerOnWaveEntry
import com.ozgen.navicloud.playback.shouldResumePausedWaveOnEntry
import com.ozgen.navicloud.playback.shouldRetryWaveFetch
import com.ozgen.navicloud.ui.components.GhostCard
import com.ozgen.navicloud.ui.components.NaviRefreshBox
import com.ozgen.navicloud.ui.components.WaveHeroCard
import com.ozgen.navicloud.ui.components.WaveHeroStrip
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
    // Волна не собралась (сервер ответил пусто или запрос упал). Отдельный флаг,
    // чтобы экран показал «не получилось» и кнопку повтора, а не пустую полку.
    val empty: Boolean = false,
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
    }

    fun refresh() {
        load(force = true)
    }

    private fun load(force: Boolean) {
        viewModelScope.launch {
            val requestedAt = com.ozgen.navicloud.playback.PlaybackMetrics.monotonicMs()
            _state.update { it.copy(loading = it.wave.isEmpty() && !force, refreshing = force) }
            // Холодная серверная сборка иногда не успевает/обрывается на первом
            // запросе; один автоматический повтор с force почти всегда играет сразу.
            var fetched = runCatching { if (force) repo.wave(force = true) else repo.firstWave() }
                .onFailure { println("DMU wave: load failed: $it") }
                .getOrElse { Wave() }
            var attempt = 0
            while (shouldRetryWaveFetch(fetched.songs.isEmpty(), attempt)) {
                attempt++
                kotlinx.coroutines.delay(600)
                fetched = runCatching { repo.wave(force = true) }
                    .onFailure { println("DMU wave: retry failed: $it") }
                    .getOrElse { fetched }
            }
            _state.update {
                it.copy(
                    wave = fetched.songs.ifEmpty { it.wave },
                    seed = if (fetched.songs.isEmpty()) it.seed else fetched.seed,
                    loading = false,
                    refreshing = false,
                    // Пусто после ответа = волна не собралась: экран скажет об этом
                    // вслух, вместо молчаливой пустой сетки (было именно так).
                    empty = fetched.songs.isEmpty() && it.wave.isEmpty(),
                )
            }
            val elapsed = com.ozgen.navicloud.playback.PlaybackMetrics.monotonicMs() - requestedAt
            println("DMU_PLAYBACK mode=wave event=queue_ready ms=$elapsed count=${fetched.songs.size}")
            val head = fetched.songs.take(WAVE_WARM_AHEAD).map { s -> s.id }
            if (force && head.isNotEmpty()) viewModelScope.launch { repo.warm(head) }
        }
    }

    /**
     * Вход на вкладку «Волна»: сразу включаем волну и открываем плеер на весь экран.
     * - другой контекст/тишина → стартуем личную волну с первого трека;
     * - волна уже в плеере играет → не перезапускаем, только раскрываем плеер;
     * - волна на паузе → продолжаем с того же места и раскрываем плеер.
     * Пустая/не загруженная волна ничего не трогает (ошибка показывается экраном).
     */
    fun onWaveScreenOpened(label: String) {
        val s = _state.value
        if (s.loading || s.wave.isEmpty()) return
        val playingContext = player.currentContext.value
        val playerState = player.state.value
        val hasTrack = playerState.currentTrack != null
        val autoStart = shouldAutoStartWave(
            loaded = true,
            hasSongs = true,
            autoStarted = false,
            currentContext = playingContext,
            hasCurrentTrack = hasTrack,
        )
        val resumePaused = shouldResumePausedWaveOnEntry(
            currentContext = playingContext,
            hasCurrentTrack = hasTrack,
            isPlaying = playerState.isPlaying,
            isBuffering = playerState.isBuffering,
        )
        val expand = shouldExpandPlayerOnWaveEntry(playingContext, hasTrack) || autoStart || resumePaused
        if (autoStart) {
            // Сюда попадает и станция-волна (Wave(station=...)): личная волна
            // стартует поверх неё, как и обещает вкладка «Волна».
            play(0, label)
        } else if (resumePaused) {
            player.togglePlayPause()
        }
        if (expand) player.requestExpand()
    }

    fun play(index: Int, label: String) {
        val songs = _state.value.wave
        if (songs.isEmpty()) return
        val start = index.coerceIn(0, songs.lastIndex)
        player.play(
            songs,
            startIndex = start,
            // Личная волна без сида: сервер собирает жанровый поток по вкусу.
            context = PlaybackContext.Wave(),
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

    // Вкладка «Волна» = «включить волну и открыть плеер на весь экран»:
    // один автоматический вход на каждое открытие экрана, не на каждую рекомпозицию.
    var entered by remember { mutableStateOf(false) }
    LaunchedEffect(state.loading, state.wave.isNotEmpty(), state.empty) {
        if (!entered && !state.loading && state.wave.isNotEmpty()) {
            entered = true
            vm.onWaveScreenOpened(strings.homeWaveSection)
        }
    }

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
            val app = LocalAppContainer.current
            val dj by app.waveDj.collectAsStateWithLifecycle()
            val scope = rememberCoroutineScope()
            Row(
                modifier = Modifier.fillMaxWidth()
                    .toggleable(dj, role = Role.Switch) { scope.launch { app.setWaveDj(it) } }
                    .padding(horizontal = 16.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text("DJ", style = MaterialTheme.typography.titleMedium)
                Text(
                    strings.waveDjDescription,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.weight(1f),
                )
                Switch(checked = dj, onCheckedChange = null)
            }
            if (state.empty && !state.loading) {
                // Раньше на этом месте была просто пустая сетка: сервер не отдал
                // волну, а экран молчал. Теперь говорим прямо и даём повтор.
                Column(
                    modifier = Modifier.fillMaxWidth().weight(1f).padding(horizontal = 32.dp),
                    verticalArrangement = Arrangement.Center,
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    Text(
                        strings.waveEmptyTitle,
                        style = MaterialTheme.typography.titleMedium,
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                    Spacer(Modifier.height(6.dp))
                    Text(
                        strings.waveEmptyBody,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        textAlign = TextAlign.Center,
                    )
                    Spacer(Modifier.height(14.dp))
                    Button(onClick = { vm.refresh() }, enabled = !state.refreshing) {
                        Text(strings.commonRefresh)
                    }
                }
            } else {
                // Волна — один поток, а не витрина плиток: одна карточка с Play,
                // дальше треки живут в очереди плеера (как у радио).
                BoxWithConstraints(
                    Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
                ) {
                    val wide = maxWidth >= 600.dp
                    val tags = waveNoteText(state.seed, strings)
                    when {
                        state.wave.isEmpty() && wide ->
                            GhostCard(Modifier.fillMaxWidth().height(92.dp), RoundedCornerShape(16.dp))
                        state.wave.isEmpty() ->
                            GhostCard(Modifier.fillMaxWidth().aspectRatio(1.9f), RoundedCornerShape(16.dp))
                        wide -> WaveHeroStrip(
                            songs = state.wave,
                            tags = tags,
                            onPlay = { vm.play(0, strings.homeWaveSection) },
                            modifier = Modifier.fillMaxWidth(),
                        )
                        else -> WaveHeroCard(
                            songs = state.wave,
                            tags = tags,
                            onPlay = { vm.play(0, strings.homeWaveSection) },
                            modifier = Modifier.fillMaxWidth().aspectRatio(1.9f),
                        )
                    }
                }
            }
        }
    }
}
