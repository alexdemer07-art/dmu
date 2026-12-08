package com.ozgen.navicloud.ui.screens.import

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavController
import com.ozgen.navicloud.data.ImportOutcome
import com.ozgen.navicloud.data.ImportStage
import com.ozgen.navicloud.data.ServerSource
import com.ozgen.navicloud.data.YandexImport
import com.ozgen.navicloud.ui.containerViewModel
import com.ozgen.navicloud.ui.i18n.LocalStrings
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

data class ImportUiState(
    val url: String = "",
    val running: Boolean = false,
    val stage: ImportStage? = null,
    val outcome: ImportOutcome? = null,
)

class ImportViewModel(private val servers: ServerSource) : ViewModel() {
    private val _state = MutableStateFlow(ImportUiState())
    val state: StateFlow<ImportUiState> = _state

    private val importer = YandexImport(servers)

    fun setUrl(value: String) {
        if (_state.value.running) return
        _state.value = _state.value.copy(url = value, outcome = null)
    }

    fun start() {
        val current = _state.value
        if (current.running || current.url.isBlank()) return
        _state.value = current.copy(running = true, outcome = null, stage = ImportStage.FETCHING)
        viewModelScope.launch {
            val outcome = importer.run(current.url) { stage ->
                _state.value = _state.value.copy(stage = stage)
            }
            _state.value = _state.value.copy(running = false, stage = null, outcome = outcome)
        }
    }
}

/**
 * Импорт плейлиста Яндекс Музыки по ссылке.
 *
 * Ссылка и треки идут через устройство: у сервера нет российского IP, а без
 * него Яндекс отвечает 451. Гайд «как сделать плейлист публичным» живёт прямо
 * на экране — иначе 404 выглядит как поломка приложения, а не как приватный
 * плейлист.
 */
@Composable
fun ImportScreen(
    navController: NavController,
    vm: ImportViewModel = containerViewModel { ImportViewModel(it.servers) },
) {
    val state by vm.state.collectAsStateWithLifecycle()
    val strings = LocalStrings.current
    var guideOpen by remember { mutableStateOf(false) }

    LaunchedEffect(state.outcome) {
        val outcome = state.outcome
        if (outcome is ImportOutcome.Failed &&
            (outcome.reason == ImportOutcome.Reason.PRIVATE || outcome.reason == ImportOutcome.Reason.NOT_A_PLAYLIST)
        ) {
            guideOpen = true
        }
    }

    Column(
        Modifier
            .fillMaxSize()
            .statusBarsPadding()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = { navController.popBackStack() }) {
                Icon(Icons.AutoMirrored.Rounded.ArrowBack, contentDescription = strings.commonBack)
            }
            Text(strings.importTitle, style = MaterialTheme.typography.titleLarge)
        }

        Spacer(Modifier.height(12.dp))
        OutlinedTextField(
            value = state.url,
            onValueChange = vm::setUrl,
            modifier = Modifier.fillMaxWidth(),
            label = { Text(strings.importLinkLabel) },
            placeholder = { Text("music.yandex.ru/playlists/…") },
            singleLine = true,
            enabled = !state.running,
        )
        Spacer(Modifier.height(8.dp))
        Text(strings.importLinkHint, style = MaterialTheme.typography.bodySmall)

        Spacer(Modifier.height(16.dp))
        Button(
            onClick = vm::start,
            enabled = !state.running && state.url.isNotBlank(),
        ) {
            Text(strings.importButton)
        }

        val status = statusText(state, strings)
        if (status != null) {
            Spacer(Modifier.height(12.dp))
            Text(status, style = MaterialTheme.typography.bodyMedium)
        }

        Spacer(Modifier.height(24.dp))
        TextButton(onClick = { guideOpen = !guideOpen }) {
            Text(strings.importHowTitle, style = MaterialTheme.typography.bodyMedium)
        }
        if (guideOpen) {
            Text(strings.importHowBody, style = MaterialTheme.typography.bodySmall)
        }

        Spacer(Modifier.height(16.dp))
        Text(strings.importVpnNote, style = MaterialTheme.typography.bodySmall)
        Spacer(Modifier.height(32.dp))
    }
}

private fun statusText(state: ImportUiState, strings: com.ozgen.navicloud.i18n.Strings): String? {
    if (state.running) {
        return when (state.stage) {
            ImportStage.RESOLVING -> strings.importStageResolving
            else -> strings.importStageFetching
        }
    }
    return when (val outcome = state.outcome) {
        null -> null
        is ImportOutcome.Done -> buildString {
            val title = outcome.playlist?.takeIf { it.isNotBlank() }
            if (title != null) append("«").append(title).append("»\n")
            append(strings.importResultFound).append(": ").append(outcome.resolved)
            append(" / ").append(outcome.lines)
            append('\n').append(strings.importResultAdded).append(": ").append(outcome.added)
            append('\n').append(strings.importResultQueued).append(": ").append(outcome.queued)
        }
        is ImportOutcome.Failed -> when (outcome.reason) {
            ImportOutcome.Reason.NOT_A_PLAYLIST -> strings.importErrNotPlaylist
            ImportOutcome.Reason.VPN -> strings.importErrVpn
            ImportOutcome.Reason.PRIVATE -> strings.importErrPrivate
            ImportOutcome.Reason.EMPTY -> strings.importErrEmpty
            ImportOutcome.Reason.UPSTREAM -> strings.importErrUpstream
            ImportOutcome.Reason.NETWORK -> strings.importErrNetwork
            ImportOutcome.Reason.SERVER -> strings.importErrServer
        }
    }
}
