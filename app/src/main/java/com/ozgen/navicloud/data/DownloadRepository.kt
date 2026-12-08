package com.ozgen.navicloud.data

import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.db.DownloadDao
import com.ozgen.navicloud.data.db.DownloadEntity
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import okhttp3.Call
import okhttp3.Request
import java.io.File
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger
import javax.inject.Inject
import javax.inject.Singleton

/** Сколько треков качаем одновременно. CDN HitMo держит 3–4 спокойно. */
private const val WORKERS = 3
/** Сколько раз пробуем один трек, прежде чем оставить его до следующего запуска. */
private const val ATTEMPTS = 3
/** Пауза между попытками: сеть «икнула» — не повод терять трек. */
private const val RETRY_DELAY_MS = 3_000L

/** Задание очереди с номером поколения: после «стереть всё» старые задания мертвы. */
private data class DownloadJob(val song: Song, val epoch: Int)

@Singleton
class DownloadRepository @Inject constructor(
    @ApplicationContext private val context: Context,
    private val downloadDao: DownloadDao,
    private val servers: ServerRepository,
    private val settings: SettingsRepository,
) : DownloadsPort {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val queue = Channel<DownloadJob>(Channel.UNLIMITED)

    /**
     * Поколение очереди. `wipeAll()` поднимает его: всё, что уже лежит в канале
     * или висит в retry, перестаёт быть нужным и не возвращает записи после стирания.
     */
    @Volatile
    private var epoch = 0

    /**
     * Сколько треков ещё в очереди. Счётчик общий для нескольких качалок,
     * поэтому атомарный: раньше это был Int, и при двух воркерах он врал.
     */
    private val queuedCount = AtomicInteger(0)

    /** Отменённые треки: очередь их пропускает, а текущий запрос обрывается. */
    private val cancelled = ConcurrentHashMap.newKeySet<String>()
    private val activeCalls = ConcurrentHashMap<String, Call>()

    private val _active = MutableStateFlow<ActiveDownload?>(null)
    override val active: StateFlow<ActiveDownload?> = _active

    /**
     * Есть ли что качать прямо сейчас. По этому признаку живёт
     * [DownloadService]: пока `true` — приложение держит foreground-сервис и
     * wake-lock, чтобы Doze не остановил очередь с погашенным экраном.
     */
    private val _busy = MutableStateFlow(false)
    val busy: StateFlow<Boolean> = _busy

    /** Поднят ли сервис загрузок: второй `startForegroundService` не нужен. */
    private var serviceStarted = false

    override val downloadedIds: Flow<List<String>> = downloadDao.observeIds()
    override val totalSizeBytes: Flow<Long> = downloadDao.observeTotalSize()
    override val totalCount: Flow<Int> = downloadDao.observeCount()

    override fun downloadsFor(serverId: Long): Flow<List<Song>> =
        downloadDao.observeAll(serverId).map { list -> list.map { it.toSong() } }

    /** Offline endless için: indirilen tüm şarkılar (Song modeli). */
    override suspend fun allDownloadedSongs(): List<Song> = downloadDao.all().map { it.toSong() }

    /** Tüm indirilenleri siler (dosyalar + kayıtlar). */
    override suspend fun clearAll() {
        downloadDao.all().forEach { File(it.filePath).delete() }
        downloadDao.deleteAll()
    }

    /**
     * «Ничего не скачивается на устройство»: очередь глушится, активные запросы
     * обрываются, готовое удаляется. Поколение растёт первым — иначе воркер,
     * который уже качал трек, докачал бы его и вернул запись.
     */
    override suspend fun wipeAll() {
        epoch++
        activeCalls.values.forEach { it.cancel() }
        activeCalls.clear()
        cancelled.clear()
        queuedCount.set(0)
        clearAll()
        _active.value = null
        drained()
    }

    init {
        // Три качалки, а не одна. Скачивание 293 любимых одной ниткой означало
        // «полтора часа на экране и обрыв на 9-м треке»: сверка при запуске
        // ставит всю очередь сразу, и каждая ошибка выкидывала трек навсегда.
        // Теперь три параллельных погружения и по три попытки на каждый трек.
        repeat(WORKERS) {
            scope.launch {
                for (job in queue) {
                    val song = job.song
                    if (job.epoch == epoch && !cancelled.contains(song.id)) {
                        awaitAllowedNetwork(song)
                        if (job.epoch == epoch && !cancelled.contains(song.id)) {
                            attempt(job)
                        }
                    }
                    if (queuedCount.decrementAndGet() <= 0) {
                        queuedCount.set(0)
                        _active.value = null
                        drained()
                    }
                }
            }
        }
    }

    /** Скачивание с повторами: одна сеть-икота не должна терять трек до перезапуска. */
    private suspend fun attempt(job: DownloadJob) {
        val song = job.song
        var last: Throwable? = null
        for (tryNo in 1..ATTEMPTS) {
            if (job.epoch != epoch || cancelled.contains(song.id)) return
            try {
                download(job)
                return
            } catch (e: Exception) {
                last = e
                if (job.epoch != epoch || cancelled.contains(song.id)) return
                android.util.Log.e(
                    "NaviDownload",
                    "İndirme hatası (${song.title}, попытка $tryNo/$ATTEMPTS)",
                    e,
                )
                if (tryNo < ATTEMPTS) delay(RETRY_DELAY_MS * tryNo)
            }
        }
        android.util.Log.e("NaviDownload", "İndirme bırakıldı: ${song.title}", last)
    }

    override fun enqueue(songs: List<Song>) {
        scope.launch {
            var added = false
            val generation = epoch
            for (song in songs) {
                if (downloadDao.byId(song.id) == null) {
                    // Новый лайк отменяет прежнюю отмену того же трека.
                    cancelled.remove(song.id)
                    queuedCount.incrementAndGet()
                    added = true
                    queue.send(DownloadJob(song, generation))
                }
            }
            if (added) startService()
        }
    }

    /**
     * Поднимает foreground-сервис загрузок. Android 12+ запрещает это из фона:
     * если не вышло — не беда, очередь пойдёт как раньше (без защиты от Doze),
     * но экран погас — и она встанет. Поэтому зовём в момент, когда приложение
     * точно на экране: сверка любимого при старте и тап по лайку.
     */
    private fun startService() {
        _busy.value = true
        if (serviceStarted) return
        serviceStarted = true
        runCatching {
            androidx.core.content.ContextCompat.startForegroundService(
                context, Intent(context, DownloadService::class.java)
            )
        }.onFailure {
            serviceStarted = false
            android.util.Log.w("NaviDownload", "сервис загрузок не поднялся", it)
        }
    }

    /** Очередь пуста: гасим сервис, чтобы не держать уведомление и wake-lock. */
    private fun drained() {
        _busy.value = false
        if (!serviceStarted) return
        serviceStarted = false
        runCatching { context.stopService(Intent(context, DownloadService::class.java)) }
    }

    override fun cancel(songId: String) {
        cancelled.add(songId)
        activeCalls.remove(songId)?.cancel()
    }

    /** Varsayılan ağın metered durumu; değişimlerde anında yeni değer basar. */
    private fun meteredFlow(): Flow<Boolean> = callbackFlow {
        val cm = context.getSystemService(ConnectivityManager::class.java)
        if (cm == null) {
            trySend(false)
            awaitClose { }
            return@callbackFlow
        }
        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
                trySend(!caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED))
            }

            override fun onLost(network: Network) {
                trySend(cm.isActiveNetworkMetered)
            }
        }
        cm.registerDefaultNetworkCallback(callback)
        trySend(cm.isActiveNetworkMetered)
        awaitClose { cm.unregisterNetworkCallback(callback) }
    }

    /**
     * "Sadece WiFi'de indir" açıkken metered ağda kuyruğu bekletir;
     * WiFi gelince (ya da ayar kapatılınca) kendiliğinden devam eder.
     */
    private suspend fun awaitAllowedNetwork(song: Song) {
        val blocked = combine(meteredFlow(), settings.downloadWifiOnly) { metered, wifiOnly ->
            metered && wifiOnly
        }
        if (blocked.first()) {
            _active.value = ActiveDownload(song.id, song.title, 0f, queuedCount.get(), waitingForWifi = true)
            blocked.first { !it }
        }
    }

    suspend fun localFile(songId: String): File? {
        val entity = downloadDao.byId(songId) ?: return null
        val file = File(entity.filePath)
        if (!file.exists()) {
            downloadDao.delete(songId)
            return null
        }
        return file
    }

    override suspend fun delete(songId: String) {
        downloadDao.byId(songId)?.let { File(it.filePath).delete() }
        downloadDao.delete(songId)
    }

    private suspend fun download(job: DownloadJob) {
        val song = job.song
        if (job.epoch != epoch || cancelled.contains(song.id)) return
        val server = servers.activeServer.first() ?: return
        val client = servers.clientFor(server)
        _active.value = ActiveDownload(song.id, song.title, 0f, queuedCount.get())

        val dir = File(context.filesDir, "music/${server.id}").apply { mkdirs() }
        val target = File(dir, "${song.id}.${song.suffix ?: "mp3"}")
        val tmp = File(dir, "${song.id}.tmp")

        val request = Request.Builder().url(client.downloadUrl(song.id)).build()
        val call = client.okHttp.newCall(request)
        activeCalls[song.id] = call
        try {
            call.execute().use { response ->
                if (!response.isSuccessful) error("İndirme başarısız: HTTP ${response.code}")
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
                            // Her 64KB'da state basmak UI'ı recomposition fırtınasına
                            // boğuyordu — en fazla ~6 emisyon/sn
                            val now = System.currentTimeMillis()
                            if (total > 0 && now - lastEmit > 150) {
                                lastEmit = now
                                _active.value = ActiveDownload(
                                    song.id, song.title, copied.toFloat() / total, queuedCount.get(),
                                )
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
        // Пока качали, человек мог стереть всё: не воскрешаем запись.
        if (job.epoch != epoch || cancelled.contains(song.id)) {
            tmp.delete()
            return
        }
        if (!tmp.renameTo(target)) {
            tmp.delete()
            error("Dosya taşınamadı")
        }

        downloadDao.insert(
            DownloadEntity(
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
        )
    }
}

fun DownloadEntity.toSong(): Song = Song(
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
