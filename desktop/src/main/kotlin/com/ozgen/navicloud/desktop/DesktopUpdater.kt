package com.ozgen.navicloud.desktop

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.util.zip.ZipInputStream

/** Метаданные десктоп-обновления: `GET <base>/desktop-version.json`. */
@Serializable
data class DesktopUpdate(
    val versionCode: Int,
    val versionName: String,
    val url: String,
    val sha256: String = "",
    val sizeBytes: Long = 0,
)

/**
 * Авто-обновление десктопа «portable ZIP → на месте»:
 * качаем zip, сверяем sha256, распаковываем в staging, запускаем `.cmd`,
 * который после выхода приложения зеркалит staging в папку установки,
 * перезапускает его и **удаляет zip** (и себя). Скачанный zip не остаётся.
 */
object DesktopUpdater {
    private val json = Json { ignoreUnknownKeys = true }

    /** Папка установки (рядом с `app/` и `runtime/`). null — запущено не из app-image. */
    fun installDir(): File? {
        val res = System.getProperty("compose.application.resources.dir") ?: return null
        // <install>/app/resources → <install>
        return File(res).parentFile?.parentFile
    }

    /** Есть ли версия новее текущей. null — нет/не удалось проверить. */
    fun check(baseUrl: String): DesktopUpdate? = runCatching {
        val base = baseUrl.trimEnd('/')
        val conn = URL("$base/desktop-version.json").openConnection() as HttpURLConnection
        conn.connectTimeout = 8000
        conn.readTimeout = 8000
        val text = conn.inputStream.use { it.readBytes().decodeToString() }
        val upd = json.decodeFromString<DesktopUpdate>(text)
        if (upd.versionCode > com.ozgen.navicloud.AppInfo.DESKTOP_VERSION_CODE) upd else null
    }.getOrNull()

    /**
     * Качает и запускает апдейтер. Возвращает true — апдейтер запущен (дальше
     * приложение должно выйти). false — не удалось (сеть/sha/распаковка).
     */
    fun apply(baseUrl: String, update: DesktopUpdate, installDir: File): Boolean = runCatching {
        val base = baseUrl.trimEnd('/')
        val tmp = File(System.getProperty("java.io.tmpdir"))
        val zip = File(tmp, "dmu-update.zip")
        val staging = File(tmp, "dmu-update")
        val cmd = File(tmp, "dmu-update.cmd")

        // 1. Скачать zip.
        val src = if (update.url.startsWith("http")) update.url else "$base/${update.url.trimStart('/')}"
        val conn = URL(src).openConnection() as HttpURLConnection
        conn.connectTimeout = 10000
        conn.readTimeout = 60000
        conn.inputStream.use { input -> zip.outputStream().use { input.copyTo(it) } }

        // 2. Сверить sha256.
        if (update.sha256.isNotBlank()) {
            val digest = MessageDigest.getInstance("SHA-256")
            zip.inputStream().use { s ->
                val buf = ByteArray(64 * 1024)
                while (true) {
                    val n = s.read(buf)
                    if (n < 0) break
                    digest.update(buf, 0, n)
                }
            }
            val hex = digest.digest().joinToString("") { "%02x".format(it) }
            if (!hex.equals(update.sha256, ignoreCase = true)) error("sha256 mismatch")
        }

        // 3. Распаковать в staging (защита от Zip Slip).
        if (staging.exists()) staging.deleteRecursively()
        staging.mkdirs()
        val stagingCanon = staging.canonicalPath
        ZipInputStream(zip.inputStream().buffered()).use { zis ->
            while (true) {
                val entry = zis.nextEntry ?: break
                val out = File(staging, entry.name)
                if (!out.canonicalPath.startsWith(stagingCanon)) error("zip slip: ${entry.name}")
                if (entry.isDirectory) {
                    out.mkdirs()
                } else {
                    out.parentFile?.mkdirs()
                    out.outputStream().use { zis.copyTo(it) }
                }
                zis.closeEntry()
            }
        }

        // 4. Апдейтер: ждёт выхода DMU, зеркалит staging → install, перезапускает,
        //    удаляет staging + zip + себя.
        val exe = File(installDir, "DMU.exe")
        cmd.writeText(
            """
            @echo off
            :wait
            timeout /t 1 /nobreak >nul
            tasklist /fi "imagename eq DMU.exe" 2>nul | find /i "DMU.exe" >nul
            if not errorlevel 1 goto wait
            robocopy "${staging.absolutePath}" "${installDir.absolutePath}" /MIR /R:5 /W:1 /NFL /NDL /NJH /NJS >nul
            start "" "${exe.absolutePath}"
            rmdir /s /q "${staging.absolutePath}"
            del /f /q "${zip.absolutePath}"
            (goto) 2>nul & del /f /q "%~f0"
            """.trimIndent(),
        )
        ProcessBuilder("cmd.exe", "/c", cmd.absolutePath).start()
        true
    }.getOrDefault(false)
}
