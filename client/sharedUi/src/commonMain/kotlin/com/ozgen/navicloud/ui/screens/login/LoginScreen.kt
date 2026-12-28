package com.ozgen.navicloud.ui.screens.login

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import com.ozgen.navicloud.ui.containerViewModel
import com.ozgen.navicloud.ui.i18n.LocalStrings
import com.ozgen.navicloud.AppInfo
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.ozgen.navicloud.core.network.Registration
import com.ozgen.navicloud.data.ServerSource
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

data class LoginUiState(
    val loading: Boolean = false,
    val error: String? = null,
    /** Сервер закрыт для свободной регистрации: показываем поле кода. */
    val needsInvite: Boolean = false,
)

class LoginViewModel(
    private val servers: ServerSource,
) : ViewModel() {
    private val _state = MutableStateFlow(LoginUiState())
    val state: StateFlow<LoginUiState> = _state

    fun connect(name: String, url: String, username: String, password: String, connectionFailedMessage: String) {
        viewModelScope.launch {
            _state.value = LoginUiState(loading = true)
            runCatching {
                servers.addServer(name.ifBlank { "Navidrome" }, url.trim(), username.trim(), password)
            }.onSuccess {
                _state.value = LoginUiState()
            }.onFailure { e ->
                _state.value = LoginUiState(error = e.message ?: connectionFailedMessage)
            }
        }
    }

    /**
     * Регистрация по инвайт-коду: сервер заводит учётку, после чего сразу
     * входим теми же логином и паролем — человек не должен вводить их дважды.
     */
    fun register(
        name: String,
        url: String,
        code: String,
        username: String,
        password: String,
        connectionFailedMessage: String,
    ) {
        viewModelScope.launch {
            _state.value = LoginUiState(loading = true)
            when (val result = Registration.register(url, code, username, password, connectionFailedMessage)) {
                Registration.Result.Ok -> runCatching {
                    servers.addServer(name.ifBlank { "Navidrome" }, url.trim(), username.trim(), password)
                }.onSuccess {
                    _state.value = LoginUiState()
                }.onFailure { e ->
                    _state.value = LoginUiState(error = e.message ?: connectionFailedMessage)
                }
                is Registration.Result.Failed -> _state.value = LoginUiState(
                    error = result.message,
                    needsInvite = result.needsInvite,
                )
            }
        }
    }
}

@Composable
fun LoginScreen(vm: LoginViewModel = containerViewModel { LoginViewModel(it.servers) }) {
    val strings = LocalStrings.current
    val state by vm.state.collectAsStateWithLifecycle()
    // Адрес сервера и имя по умолчанию — из сборки: под этот сервер приложение
    // и сделано. Поля показываем только по кнопке «Другой сервер».
    val name = androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(AppInfo.NAME) }
    val url = androidx.compose.runtime.remember {
        androidx.compose.runtime.mutableStateOf(AppInfo.DEFAULT_SERVER_URL)
    }
    val username = androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf("") }
    val password = androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf("") }
    var advanced by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(false) }
    // Режим формы: вход или регистрация по коду. Регистрация живёт здесь же,
    // потому что до появления учётки других экранов у человека нет.
    var registering by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(false) }
    val invite = androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf("") }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .windowInsetsPadding(WindowInsets.safeDrawing)
            .padding(24.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        // На ПК окно 1280 px: без потолка ширины поля растягивались на весь
        // экран и форма выглядела «простынёй». На телефоне 420 dp не мешают.
        Column(
            modifier = Modifier.widthIn(max = 420.dp).fillMaxWidth(),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
        Text(AppInfo.NAME, style = MaterialTheme.typography.headlineLarge, color = MaterialTheme.colorScheme.primary)
        Spacer(Modifier.height(4.dp))
        Text(
            if (registering) strings.loginRegisterSubtitle else strings.loginSubtitle,
            style = MaterialTheme.typography.bodyLarge,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Spacer(Modifier.height(32.dp))

        if (registering && state.needsInvite) {
            // Поле кода — только когда сервер сам его потребовал: в обычной
            // регистрации оно путает («какой ещё код?»).
            OutlinedTextField(
                value = invite.value,
                onValueChange = { invite.value = it },
                label = { Text(strings.loginInviteCode) },
                placeholder = { Text(strings.loginInviteHint) },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(12.dp))
        }

        if (advanced) {
            OutlinedTextField(
                value = name.value,
                onValueChange = { name.value = it },
                label = { Text(strings.loginServerName) },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(12.dp))
            OutlinedTextField(
                value = url.value,
                onValueChange = { url.value = it },
                label = { Text(strings.loginServerUrl) },
                placeholder = { Text(strings.loginServerUrlHint) },
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(12.dp))
        }
        OutlinedTextField(
            value = username.value,
            onValueChange = { username.value = it },
            label = { Text(strings.loginUsername) },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        Spacer(Modifier.height(12.dp))
        OutlinedTextField(
            value = password.value,
            onValueChange = { password.value = it },
            label = { Text(strings.loginPassword) },
            singleLine = true,
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
            modifier = Modifier.fillMaxWidth(),
        )

        if (state.error != null) {
            Spacer(Modifier.height(12.dp))
            Text(state.error!!, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium)
        }

        Spacer(Modifier.height(24.dp))
        Button(
            onClick = {
                if (registering) {
                    vm.register(name.value, url.value, invite.value, username.value, password.value, strings.loginConnectionFailed)
                } else {
                    vm.connect(name.value, url.value, username.value, password.value, strings.loginConnectionFailed)
                }
            },
            enabled = !state.loading && url.value.isNotBlank() &&
                username.value.isNotBlank() && password.value.isNotBlank(),
            modifier = Modifier.fillMaxWidth(),
        ) {
            if (state.loading) {
                CircularProgressIndicator(
                    modifier = Modifier.size(20.dp),
                    strokeWidth = 2.dp,
                    color = MaterialTheme.colorScheme.onPrimary,
                )
            } else {
                Text(if (registering) strings.loginRegister else strings.loginConnect)
            }
        }
        // Свой сервер — редкий случай, но совсем без него нельзя: спрятан за
        // текстовой кнопкой, чтобы обычный вход оставался в два поля.
        if (!advanced) {
            TextButton(onClick = { advanced = true }) {
                Text(strings.loginOtherServer, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        // Вторая дверь — такой же кнопкой, а не серым текстом: у нового человека
        // «создать аккаунт» должен бросаться в глаза, иначе он ищет, где регистрация.
        Spacer(Modifier.height(4.dp))
        OutlinedButton(
            onClick = {
                registering = !registering
                invite.value = ""
            },
            enabled = !state.loading,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(if (registering) strings.loginHaveAccount else strings.loginRegister)
        }
        }
    }
}
