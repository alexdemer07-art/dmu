package com.ozgen.navicloud.update

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import androidx.core.content.FileProvider
import com.ozgen.navicloud.data.ServerRepository
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.security.MessageDigest
import javax.inject.Inject
import javax.inject.Singleton

/**
 * Обновление приложения с собственного сервера.
 *
 * Актуальный APK и `version.json` лежат статикой рядом с PWA, то есть по тому же
 * адресу, что и музыка: `https://<сервер>/version.json` и `https://<сервер>/DMU.apk`.
 * Авторизация не нужна — это публичные файлы, ровно как сама веб-оболочка.
 *
 * Здесь три шага и ничего больше: узнать версию, скачать файл, отдать его
 * системному установщику. Установка «поверх» сохраняет данные, потому что
 * подпись та же (debug keystore в `app/build.gradle.kts`); если подпись когда-то
 * сменится, Android откажет — и это будет честная ошибка, а не тихая поломка.
 */
@Singleton
class AppUpdater @Inject constructor(
    @ApplicationContext private val context: Context,
    private val okHttp: OkHttpClient,
    private val servers: ServerRepository,
) {
    /** Что сервер рассказал о свежей сборке. */
    data class Remote(
        val versionCode: Int,
        val versionName: String,
        val sha256: String,
        val url: String,
    )

    sealed interface Check {
        /** Обновляться не на что: версия та же или сервер молчит про новее. */
        data class UpToDate(val version: String) : Check
        data class Available(val remote: Remote) : Check
        data class Failed(val reason: String) : Check
    }

    private val json = Json { ignoreUnknownKeys = true }

    /** Адрес активного сервера: обновления приезжают оттуда же, где живёт музыка. */
    private suspend fun baseUrl(): String? =
        servers.activeServer.first()?.baseUrl?.trimEnd('/')?.takeIf { it.isNotBlank() }

    /**
     * `currentCode` передаётся снаружи (`BuildConfig.VERSION_CODE` из `:app`):
     * `:shared` не знает про Android-сборку и знать не должен.
     */
    suspend fun check(currentCode: Int, currentName: String): Check = withContext(Dispatchers.IO) {
        val base = baseUrl() ?: return@withContext Check.Failed("нет активного сервера")
        val remote = try {
            fetchManifest(base)
        } catch (e: Exception) {
            return@withContext Check.Failed(e.message ?: e.javaClass.simpleName)
        }
        if (UpdateVersion.isNewer(currentCode, remote.versionCode)) {
            Check.Available(remote)
        } else {
            Check.UpToDate(currentName)
        }
    }

    private fun fetchManifest(base: String): Remote {
        val request = Request.Builder().url("$base/version.json").build()
        okHttp.newCall(request).execute().use { response ->
            if (!response.isSuccessful) error("HTTP ${response.code}")
            val body = response.body?.string().orEmpty()
            val root = json.parseToJsonElement(body).jsonObject
            val code = root["versionCode"]?.jsonPrimitive?.int
                ?: error("в version.json нет versionCode")
            val name = root["versionName"]?.jsonPrimitive?.content ?: "новая версия"
            val sha = root["sha256"]?.jsonPrimitive?.content.orEmpty().lowercase()
            val url = root["url"]?.jsonPrimitive?.content ?: "DMU.apk"
            return Remote(versionCode = code, versionName = name, sha256 = sha, url = url)
        }
    }

    /**
     * Качает APK и сверяет sha256. Не сошлось — файл удаляется: ставить битый
     * или чужой APK нельзя, а «почти скачалось» на телефоне выглядит как рабочий
     * установщик, который падает на проверке подписи.
     */
    suspend fun download(remote: Remote, onProgress: (Float) -> Unit): File =
        withContext(Dispatchers.IO) {
            val base = baseUrl() ?: error("нет активного сервера")
            val target = urlOf(base, remote.url)
            val dir = File(context.cacheDir, "update").apply { mkdirs() }
            val apk = File(dir, "DMU.apk")
            val tmp = File(dir, "DMU.apk.tmp")

            val request = Request.Builder().url(target).build()
            val digest = MessageDigest.getInstance("SHA-256")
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
                            if (total > 0) onProgress(copied.toFloat() / total)
                        }
                    }
                }
            }

            val actual = digest.digest().joinToString("") { "%02x".format(it) }
            if (remote.sha256.isNotEmpty() && actual != remote.sha256) {
                tmp.delete()
                error("sha256 не сошёлся")
            }
            if (!tmp.renameTo(apk)) {
                tmp.delete()
                error("не удалось сохранить файл")
            }
            apk
        }

    private fun urlOf(base: String, path: String): String =
        if (path.startsWith("http://") || path.startsWith("https://")) path
        else "$base/${path.trimStart('/')}"

    /** Есть ли право ставить APK из этого приложения. */
    fun canInstall(): Boolean = context.packageManager.canRequestPackageInstalls()

    /** Системный экран «Установка неизвестных приложений» для нашего пакета. */
    fun installPermissionIntent(): Intent =
        Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${context.packageName}"))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)

    /** Отдаёт APK системному установщику. Вызывать только когда [canInstall]. */
    fun install(apk: File) {
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", apk)
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, "application/vnd.android.package-archive")
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        context.startActivity(intent)
    }
}
