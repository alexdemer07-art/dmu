package com.ozgen.navicloud.update

import android.content.Context
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.security.MessageDigest
import javax.inject.Inject
import javax.inject.Singleton

/**
 * Скачивание APK обновления и его состояние для интерфейса.
 *
 * Живёт отдельно от экрана настроек, потому что тянуть 75 МБ из корутины
 * экрана нельзя: экран погас — процесс заморозили, и загрузка умерла
 * («обновление сбрасывается, приходится держать экран включённым»). Саму
 * работу держит [UpdateService], а здесь — прогресс, файл и проверка целостности.
 */
@Singleton
class UpdateDownloads @Inject constructor(
    @ApplicationContext private val context: Context,
    private val okHttp: OkHttpClient,
) {
    sealed interface State {
        data object Idle : State
        data class Downloading(val percent: Int) : State
        data object Ready : State
        data class Failed(val reason: String) : State
    }

    private val _state = MutableStateFlow<State>(State.Idle)
    val state: StateFlow<State> = _state

    /** Готовый APK в кэше. `cacheDir` система вправе почистить — тогда качаем заново. */
    val apk: File
        get() = File(File(context.cacheDir, "update"), "DMU.apk")

    fun reset() {
        _state.value = State.Idle
    }

    fun markDownloading(percent: Int) {
        _state.value = State.Downloading(percent.coerceIn(0, 100))
    }

    fun markReady() {
        _state.value = State.Ready
    }

    fun markFailed(reason: String) {
        _state.value = State.Failed(reason)
    }

    /**
     * Качает APK и сверяет sha256. Не сошлось — файл удаляется: ставить битый
     * или чужой APK нельзя, а «почти скачалось» на телефоне выглядит как рабочий
     * установщик, который падает на проверке подписи.
     */
    suspend fun fetch(url: String, sha256: String, onProgress: (Int) -> Unit): File =
        withContext(Dispatchers.IO) {
            val dir = apk.parentFile ?: error("нет каталога для обновления")
            dir.mkdirs()
            val target = apk
            val tmp = File(dir, "DMU.apk.tmp")

            val request = Request.Builder().url(url).build()
            val digest = MessageDigest.getInstance("SHA-256")
            var lastPercent = -1
            okHttp.newCall(request).execute().use { response ->
                if (!response.isSuccessful) error("HTTP ${response.code}")
                val body = response.body ?: error("пустой ответ")
                val total = body.contentLength()
                body.byteStream().use { input ->
                    tmp.outputStream().use { output ->
                        val buffer = ByteArray(64 * 1024)
                        var copied = 0L
                        while (true) {
                            val read = input.read(buffer)
                            if (read < 0) break
                            output.write(buffer, 0, read)
                            digest.update(buffer, 0, read)
                            copied += read
                            if (total > 0) {
                                val percent = (copied * 100 / total).toInt()
                                if (percent != lastPercent) {
                                    lastPercent = percent
                                    onProgress(percent)
                                }
                            }
                        }
                    }
                }
            }

            val actual = digest.digest().joinToString("") { "%02x".format(it) }
            if (sha256.isNotEmpty() && actual != sha256) {
                tmp.delete()
                error("sha256 не сошёлся")
            }
            if (!tmp.renameTo(target)) {
                tmp.delete()
                error("не удалось сохранить файл")
            }
            target
        }
}
