package com.ozgen.navicloud.desktop

import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.ActiveDownload
import com.ozgen.navicloud.data.DownloadsPort
import com.ozgen.navicloud.data.ServerSource
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import okhttp3.Call
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.util.concurrent.ConcurrentHashMap

/** Задание очереди с номером поколения: после «стереть всё» старые задания мертвы. */
private data class DownloadJob(val song: Song, val epoch: Int)

/**
 * Masaüstü indirme sistemi — Android DownloadRepository'nin JVM karşılığı.
 * Dosyalar ~/.navicloud/music/{serverId}/, kayıt defteri downloads.json.
 * KALICI depo: akış/görsel cache'lerinden tamamen ayrı, eviction yok.
 */
class DesktopDownloads(
    private val servers: ServerSource,
    private val okHttp: OkHttpClient,
) : DownloadsPort {
    @Serializable
    private data class Entry(
        val songId: String,
        val serverId: Long,
        val title: String,
        val artist: String? = null,
        val album: String? = null,
        val albumId: String? = null,
        val coverArt: String? = null,
        val duration: Int = 0,
        val track: Int? = null,
        val filePath: String,
        val sizeBytes: Long = 0,
        val downloadedAt: Long = 0,
    )

    private val root = File(System.getProperty("user.home"), ".navicloud")
    private val indexFile = File(root, "downloads.json")

    /** Папка треков: из настроек, фолбэк — ~/.navicloud/music. */
    private fun musicDir(): File =
        File(DesktopPrefs.downloadsDir).let { if (it.isDirectory || it.mkdirs()) it else File(root, "music") }
    private val json = Json { ignoreUnknownKeys = true; explicitNulls = false }
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val queue = Channel<DownloadJob>(Channel.UNLIMITED)
    private var queuedCount = 0

    /**
     * Поколение очереди. `wipeAll()` поднимает его: всё, что лежит в канале или
     * ещё не записано в индекс, после стирания отбрасывается.
     */
    @Volatile
    private var epoch = 0

    /** Отменённые треки: очередь их пропускает, а текущий запрос обрывается. */
    private val cancelled = ConcurrentHashMap.newKeySet<String>()
    private val activeCalls = ConcurrentHashMap<String, Call>()

    private val entries = MutableStateFlow(loadIndex())

    private fun loadIndex(): List<Entry> = runCatching {
        json.decodeFromString<List<Entry>>(indexFile.readText())
            .filter { File(it.filePath).exists() }
    }.getOrDefault(emptyList())

    private fun saveIndex() {
        runCatching {
            indexFile.parentFile?.mkdirs()
            indexFile.writeText(
                json.encodeToString(
                    kotlinx.serialization.builtins.ListSerializer(Entry.serializer()),
                    entries.value,
                )
            )
        }
    }

    private val _active = MutableStateFlow<ActiveDownload?>(null)
    override val active: StateFlow<ActiveDownload?> = _active

    override val downloadedIds: Flow<List<String>> = entries.map { list -> list.map { it.songId } }
    override val totalSizeBytes: Flow<Long> = entries.map { list -> list.sumOf { it.sizeBytes } }
    override val totalCount: Flow<Int> = entries.map { it.size }

    override fun downloadsFor(serverId: Long): Flow<List<Song>> =
        entries.map { list -> list.filter { it.serverId == serverId }.map { it.toSong() } }

    override suspend fun allDownloadedSongs(): List<Song> = entries.value.map { it.toSong() }

    /** Player için: indirilmişse yerel dosya yolu. */
    fun localPath(songId: String): String? =
        entries.value.firstOrNull { it.songId == songId }?.filePath
            ?.takeIf { File(it).exists() }

    init {
        scope.launch {
            // Файлы, которые в прошлый раз держал плеер, добиваем, как только можем.
            retryPendingDeletes()
            for (job in queue) {
                val song = job.song
                if (job.epoch == epoch && !cancelled.contains(song.id)) {
                    runCatching { download(job) }
                        .onFailure { println("İndirme hatası: ${song.title} — ${it.message}") }
                }
                queuedCount = (queuedCount - 1).coerceAtLeast(0)
                if (queuedCount == 0) _active.value = null
            }
        }
    }

    override fun enqueue(songs: List<Song>) {
        scope.launch {
            val have = entries.value.map { it.songId }.toSet()
            val generation = epoch
            for (song in songs) {
                if (song.id !in have) {
                    cancelled.remove(song.id)
                    queuedCount++
                    queue.send(DownloadJob(song, generation))
                }
            }
        }
    }

    override fun cancel(songId: String) {
        cancelled.add(songId)
        activeCalls.remove(songId)?.cancel()
    }

    override suspend fun delete(songId: String) {
        entries.value.firstOrNull { it.songId == songId }?.let { File(it.filePath).delete() }
        entries.value = entries.value.filter { it.songId != songId }
        saveIndex()
    }

    override suspend fun clearAll() {
        entries.value.forEach { File(it.filePath).delete() }
        entries.value = emptyList()
        saveIndex()
    }

    /**
     * «Ничего не скачивается на устройство»: очередь устаревает (поколение
     * растёт), активный запрос обрывается, всё готовое удаляется.
     *
     * Windows не даёт удалить файл, который держит плеер: такой путь уходит в
     * `pendingDeletes` и добивается при следующем запуске, а не остаётся тайным
     * мусором в папке загрузок.
     */
    override suspend fun wipeAll() {
        epoch++
        activeCalls.values.forEach { it.cancel() }
        activeCalls.clear()
        cancelled.clear()
        queuedCount = 0
        val leftovers = mutableListOf<String>()
        entries.value.forEach { entry ->
            val file = File(entry.filePath)
            if (file.exists() && !file.delete()) leftovers += entry.filePath
        }
        entries.value = emptyList()
        saveIndex()
        if (leftovers.isNotEmpty()) DesktopPrefs.pendingDeletes = DesktopPrefs.pendingDeletes + leftovers
        _active.value = null
    }

    /** Добивает файлы, которые в прошлый раз не отдавались (открыты плеером). */
    private fun retryPendingDeletes() {
        val pending = DesktopPrefs.pendingDeletes
        if (pending.isEmpty()) return
        val left = pending.filter { path ->
            val file = File(path)
            file.exists() && !file.delete()
        }
        if (left.size != pending.size) DesktopPrefs.pendingDeletes = left
    }

    /**
     * "Sadece Wi-Fi'de indir" açıkken metered ağda kuyruğu bekletir; Wi-Fi gelince
     * (ya da ayar kapatılınca) kendiliğinden devam eder. Metered tespit edilemezse
     * (fail-open) bloklamaz — bkz. [DesktopNetwork].
     */
    private suspend fun awaitAllowedNetwork(song: Song) {
        fun blocked() = DesktopPrefs.downloadWifiOnly && DesktopNetwork.isMetered()
        if (blocked()) {
            _active.value = ActiveDownload(song.id, song.title, 0f, queuedCount, waitingForWifi = true)
            while (blocked()) kotlinx.coroutines.delay(3000)
        }
    }

    private suspend fun download(job: DownloadJob) {
        val song = job.song
        if (job.epoch != epoch || cancelled.contains(song.id)) return
        awaitAllowedNetwork(song)
        if (job.epoch != epoch || cancelled.contains(song.id)) return
        val server = servers.activeServer.first() ?: return
        val client = servers.clientFor(server)
        _active.value = ActiveDownload(song.id, song.title, 0f, queuedCount)

        val dir = File(musicDir(), "${server.id}").apply { mkdirs() }
        val tmp = File(dir, "${song.id}.tmp")

        // Dmu: /rest/download требует ПК-держателя, без него отдаёт JSON-ошибку.
        // /rest/stream сервер резолвит из источника или отдаёт с пира — это настоящий звук.
        val request = Request.Builder().url(client.streamUrl(song.id)).build()
        // Резолв источника на сервере занимает 15-27 с до первого байта; дефолтный
        // read-timeout 10 с обрывал скачивание не-кэшированных треков.
        val dlHttp = client.okHttp.newBuilder()
            .readTimeout(120, java.util.concurrent.TimeUnit.SECONDS)
            .callTimeout(0, java.util.concurrent.TimeUnit.SECONDS)
            .build()
        val call = dlHttp.newCall(request)
        activeCalls[song.id] = call
        var contentType = ""
        try {
            call.execute().use { response ->
                if (!response.isSuccessful) error("İndirme başarısız: HTTP ${response.code}")
                contentType = response.header("Content-Type").orEmpty().lowercase()
                // Никогда не сохраняем JSON/текст (ошибку сервера) как трек.
                if (contentType.startsWith("application/json") || contentType.startsWith("text/")) {
                    error("İndirme ses değil: ${contentType}")
                }
                val body = response.body ?: error("Boş yanıt")
                val total = body.contentLength()
                body.byteStream().use { input ->
                    tmp.outputStream().use { output ->
                        val buffer = ByteArray(64 * 1024)
                        var copied = 0L
                        var lastEmit = 0L
                        while (true) {
                            if (job.epoch != epoch || cancelled.contains(song.id)) error("cancelled")
                            val read = input.read(buffer)
                            if (read < 0) break
                            output.write(buffer, 0, read)
                            copied += read
                            val now = System.currentTimeMillis()
                            if (total > 0 && now - lastEmit > 150) {
                                lastEmit = now
                                _active.value = ActiveDownload(song.id, song.title, copied.toFloat() / total, queuedCount)
                            }
                        }
                    }
                }
            }
        } catch (e: Exception) {
            tmp.delete()
            throw e
        } finally {
            activeCalls.remove(song.id)
        }
        if (job.epoch != epoch || cancelled.contains(song.id)) {
            tmp.delete()
            return
        }
        val ext = when {
            contentType.contains("mp4") || contentType.contains("m4a") || contentType.contains("aac") -> "m4a"
            contentType.contains("mpeg") -> "mp3"
            contentType.contains("ogg") || contentType.contains("opus") -> "ogg"
            contentType.contains("flac") -> "flac"
            else -> song.suffix ?: "mp3"
        }
        val target = File(dir, "${song.id}.$ext")
        tmp.copyTo(target, overwrite = true)
        tmp.delete()

        entries.value = entries.value + Entry(
            songId = song.id,
            serverId = server.id,
            title = song.title,
            artist = song.artist,
            album = song.album,
            albumId = song.albumId,
            coverArt = song.coverArt,
            duration = song.duration,
            track = song.track,
            filePath = target.absolutePath,
            sizeBytes = target.length(),
            downloadedAt = System.currentTimeMillis(),
        )
        saveIndex()
    }

    private fun Entry.toSong(): Song = Song(
        id = songId,
        title = title,
        album = album,
        albumId = albumId,
        artist = artist,
        artistId = null,
        coverArt = coverArt,
        duration = duration,
        track = track,
        discNumber = null,
        year = null,
        bitRate = null,
        suffix = File(filePath).extension.ifBlank { null },
        contentType = null,
        size = sizeBytes,
        starred = false,
    )
}
