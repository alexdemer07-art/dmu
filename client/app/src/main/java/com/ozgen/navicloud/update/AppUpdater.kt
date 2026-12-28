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
import javax.inject.Inject
import javax.inject.Singleton

/**
 * Обновление приложения с собственного сервера.
 *
 * Актуальный APK и `version.json` лежат статикой рядом с PWA, то есть по тому же
 * адресу, что и музыка: `https://<сервер>/version.json` и `https://<сервер>/DMU.apk`.
 * Авторизация не нужна — это публичные файлы, ровно как сама веб-оболочка.
 *
 * Здесь два шага: узнать версию и отдать скачанный APK системному установщику.
 * Само скачивание живёт в [UpdateService] — иначе экран погаснет и процесс
 * заморозят посреди загрузки.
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

    /** Полный адрес APK для [UpdateService]: относительный путь из манифеста + база. */
    suspend fun absoluteUrl(remote: Remote): String? {
        if (remote.url.startsWith("http://") || remote.url.startsWith("https://")) return remote.url
        val base = baseUrl() ?: return null
        return "$base/${remote.url.trimStart('/')}"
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
