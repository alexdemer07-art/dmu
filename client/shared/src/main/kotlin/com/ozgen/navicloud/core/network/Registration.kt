package com.ozgen.navicloud.core.network

import com.ozgen.navicloud.core.network.dto.SubsonicEnvelope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import retrofit2.http.Body
import retrofit2.http.POST
import java.util.concurrent.TimeUnit

@Serializable
data class RegisterBody(val code: String, val username: String, val password: String)

interface RegisterApi {
    /** `auth/register` относительно `<адрес>/api/`. Токенов ещё нет — код инвайта и есть пароль. */
    @POST("auth/register")
    suspend fun register(@Body body: RegisterBody): SubsonicEnvelope
}

/**
 * Регистрация по инвайт-коду: единственный запрос, которому не нужны ни логин,
 * ни пароль сервера. Живёт отдельно от [SubsonicClient], потому что адрес
 * вводится в форме и клиента этого сервера ещё не существует.
 */
object Registration {

    sealed interface Result {
        data object Ok : Result

        /** `needsInvite` — сервер закрыт для свободной регистрации и просит код. */
        data class Failed(val message: String, val needsInvite: Boolean = false) : Result
    }

    private val json = Json {
        ignoreUnknownKeys = true
        coerceInputValues = true
        explicitNulls = false
    }

    private val http = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .build()

    suspend fun register(
        baseUrl: String,
        code: String,
        username: String,
        password: String,
        fallbackMessage: String,
    ): Result = withContext(Dispatchers.IO) {
        val base = baseUrl.trim().trimEnd('/')
        // Код может быть пустым: сервер пускает без него, если владелец включил
        // открытую регистрацию. Решает сервер, а не клиент.
        if (base.isBlank()) return@withContext Result.Failed(fallbackMessage)
        val url = "$base/api/".toHttpUrlOrNull() ?: return@withContext Result.Failed(fallbackMessage)

        val api = Retrofit.Builder()
            .baseUrl(url)
            .client(http)
            .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
            .build()
            .create(RegisterApi::class.java)

        runCatching {
            api.register(RegisterBody(code.trim(), username.trim(), password))
        }.fold(
            onSuccess = { envelope ->
                val response = envelope.response
                if (response.status == "ok") {
                    Result.Ok
                } else {
                    // Сервер намеренно отвечает одинаково на «нет кода», «истёк»,
                    // «уже занят логин» — текст показываем как есть. Отдельный код
                    // 20 значит «свободной регистрации нет, нужен код приглашения»:
                    // только тогда клиент показывает поле кода.
                    val error = response.error
                    Result.Failed(
                        message = error?.message ?: fallbackMessage,
                        needsInvite = error?.code == INVITE_REQUIRED_CODE,
                    )
                }
            },
            onFailure = { error -> Result.Failed(error.message ?: fallbackMessage) },
        )
    }

    /** `SubsonicError(20)` в `/api/auth/register`: сервер просит код приглашения. */
    private const val INVITE_REQUIRED_CODE = 20
}
