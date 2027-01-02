package com.ozgen.navicloud.desktop

import com.ozgen.navicloud.audio.SleepTimerPreset
import com.ozgen.navicloud.audio.SleepTimerState
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.StreamQuality
import com.ozgen.navicloud.playback.ListenMeter
import com.ozgen.navicloud.playback.ListenPacket
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.playback.PlaybackMedia
import com.ozgen.navicloud.playback.PlaybackMetrics
import com.ozgen.navicloud.playback.PlaybackQueue
import com.ozgen.navicloud.playback.PlayerController
import com.ozgen.navicloud.playback.PlayerUiState
import com.ozgen.navicloud.playback.PodcastProgressMeter
import com.ozgen.navicloud.playback.QueueTrack
import com.ozgen.navicloud.playback.ProxyCooldown
import com.ozgen.navicloud.playback.RepeatMode
import com.ozgen.navicloud.playback.MAX_CONSECUTIVE_PLAYBACK_ERRORS
import com.ozgen.navicloud.playback.ShuffleCycle
import com.ozgen.navicloud.playback.queuePrefixToDrop
import com.ozgen.navicloud.playback.DJ_MIN_FADE_MS
import com.ozgen.navicloud.playback.DJ_PREPARE_MS
import com.ozgen.navicloud.playback.DJ_TICK_MS
import com.ozgen.navicloud.playback.WaveDjFade
import com.ozgen.navicloud.playback.canMixWave
import com.ozgen.navicloud.playback.WaveQueuePolicy
import com.ozgen.navicloud.playback.clampPodcastSpeed
import com.ozgen.navicloud.playback.continuationFor
import com.ozgen.navicloud.playback.endlessAfterPlay
import com.ozgen.navicloud.playback.isPodcastId
import com.ozgen.navicloud.playback.podcastAdvanceIndex
import com.ozgen.navicloud.playback.playbackStartIndex
import com.ozgen.navicloud.playback.shouldSubmitScrobble
import com.ozgen.navicloud.playback.warmAheadIds
import com.ozgen.navicloud.playback.withProxyStreamFlag
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import java.util.UUID

/**
 * [PlayerController]'ın masaüstü (libmpv) implementasyonu.
 *
 * Media3'ün aksine mpv'de kuyruk modeli kullanmıyoruz: kuyruk BURADA
 * yaşar (tek doğruluk kaynağı), mpv'ye her seferinde tek dosya verilir.
 * Parça bitişi poll ile yakalanır (idle'a düşüş) ve kuyruk ilerletilir.
 * UID işlemleri Android'dekiyle aynı sözleşmeye uyar.
 */
class MpvPlayerController(
    engine: AudioEngine,
    private val musicRepository: PlaybackMedia,
    private val queueCore: PlaybackQueue,
    private val quality: StateFlow<StreamQuality> = MutableStateFlow(StreamQuality.RAW),
    /** İndirilmişse yerel dosya yolu — offline ve veri tasarrufu için önce yerel. */
    private val localFile: (String) -> String? = { null },
    private val nowMs: () -> Long = System::currentTimeMillis,
    private val pollIntervalMs: Long = 500L,
    private val startupTimeoutMs: Long = 20_000L,
    private val idleGraceMs: Long = 3_000L,
    private val route: ProxyCooldown = ProxyCooldown(network = ::networkSnapshot),
    private val proxyFallbackEnabled: () -> Boolean = route::useProxy,
    private val markProxyFallback: () -> Unit = route::markFailure,
    coroutineScope: CoroutineScope? = null,
    private val waveDj: StateFlow<Boolean> = MutableStateFlow(false),
    private val secondDeck: (() -> AudioEngine)? = null,
) : PlayerController {
    private val metrics = PlaybackMetrics("desktop")
    private var pendingClick: Pair<String, Long>? = null
    private var lastSaveMs = 0L

    // Kuyruk mutasyonları UI (AWT EDT), MPRIS (dbus thread) ve poll döngüsünden gelir.
    // Düz ArrayList'e eşzamanlı addAll/removeAt, elemanı iki pozisyonda bırakabiliyordu
    // (kuyruk ekranında "duplicate LazyColumn key" çökmesi) — tüm erişim tek worker'a
    // serileştirilir: public API'ler scope.launch'a sarılıdır.
    @OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
    private val scope = coroutineScope
        ?: CoroutineScope(SupervisorJob() + Dispatchers.Default.limitedParallelism(1))

    @Volatile private var engine = engine
    private var spare: AudioEngine? = null
    private var djJob: Job? = null
    private var djNextUid: String? = null
    private var djLocal = false
    private var djProxy = false

    private val queue = mutableListOf<QueueTrack>()
    private var index = -1
    private var loadedAtMs = 0L
    private var trackActive = false // loadfile sonrası gerçekten çalmaya başladı mı
    private var awaitingStart = false // loadfile verildi, ilk sesi/ilerlemeyi bekliyoruz
    private var currentSkipAttempts = 0
    private var playbackGeneration = 0L
    private var queueGeneration = 0L
    private var currentUsedProxy = false
    private var currentIsLocal = false
    private var currentStartMs = 0L
    private var stalledSince: Long? = null

    // Точные секунды прослушивания для дашборда и волны (как listen.mjs в вебе).
    private val listenMeter = ListenMeter(
        send = { packet: ListenPacket ->
            scope.launch {
                musicRepository.reportListen(
                    packet.trackId,
                    packet.seconds,
                    packet.completed,
                    packet.qualified,
                )
            }
        },
        now = nowMs,
    )
    private var meterTrackId: String? = null
    private var meterPlaying = false

    private fun trackListenMeter(idle: Boolean, posSec: Double) {
        val trackId = queue.getOrNull(index)?.song?.id
        val playing = trackActive && !engine.isPaused && !idle && !engine.isBuffering && trackId != null
        if (trackId != meterTrackId) {
            listenMeter.switchTo(trackId)
            meterTrackId = trackId
            meterPlaying = false
        }
        val posMs = (posSec * 1000).toLong()
        if (playing) {
            if (!meterPlaying) {
                listenMeter.play(posMs)
                meterPlaying = true
            } else {
                listenMeter.tick(posMs)
            }
        } else if (meterPlaying) {
            listenMeter.pause()
            listenMeter.flush()
            meterPlaying = false
        }
    }

    private val _state = MutableStateFlow(PlayerUiState())
    override val state: StateFlow<PlayerUiState> = _state

    private val _contextLabel = MutableStateFlow<String?>(null)
    override val contextLabel: StateFlow<String?> = _contextLabel

    private val _currentContext = MutableStateFlow<PlaybackContext?>(null)
    override val currentContext: StateFlow<PlaybackContext?> = _currentContext

    private val _endless = MutableStateFlow(false)
    override val endless: StateFlow<Boolean> = _endless

    private val _expandRequests = MutableStateFlow(0)
    override val expandRequests: StateFlow<Int> = _expandRequests

    private val _playbackSpeed = MutableStateFlow(1.0f)
    override val playbackSpeed: StateFlow<Float> = _playbackSpeed
    private val _playbackError = MutableStateFlow<String?>(null)
    override val playbackError: StateFlow<String?> = _playbackError

    override val streamQuality: StateFlow<StreamQuality> get() = quality

    override val positionMs: Long get() = (engine.positionSec * 1000).toLong()
    override val durationMs: Long get() = (engine.durationSec * 1000).toLong()

    override fun setSpeed(speed: Float) {
        val clamped = clampPodcastSpeed(speed)
        _playbackSpeed.value = clamped
        if (playbackContext is PlaybackContext.Podcast) {
            engine.setSpeed(clamped)
            syncState()
        }
    }

    override fun retryFailedPlayback() {
        _playbackError.value = null
        if (queue.isEmpty() || index !in queue.indices) return
        playAt(index, startMs = queue[index].song.resumePositionMs, useProxy = false)
    }

    private val podcastProgressMeter = PodcastProgressMeter(intervalMs = 15_000L, nowMs = nowMs)
    private var podcastEpisodeId: String? = null
    private var podcastDurationMs: Long = 0L
    private var podcastWasPlaying = false

    private fun isPodcastContext(): Boolean = playbackContext is PlaybackContext.Podcast

    private fun sendPodcastProgress(episodeId: String, positionMs: Long, durationMs: Long) {
        if (episodeId.isBlank()) return
        scope.launch {
            musicRepository.reportPodcastProgress(
                episodeId,
                positionMs.coerceAtLeast(0),
                durationMs.coerceAtLeast(0),
            )
        }
    }

    private fun flushPodcastProgress(positionOverride: Long? = null) {
        val epId = podcastEpisodeId ?: return
        val pos = positionOverride ?: positionMs
        val dur = if (podcastDurationMs > 0) podcastDurationMs else durationMs
        sendPodcastProgress(epId, pos, dur)
    }

    private fun completePodcastEpisode() {
        val epId = podcastEpisodeId ?: queue.getOrNull(index)?.song?.id ?: return
        val dur = podcastDurationMs.takeIf { it > 0 } ?: durationMs
        sendPodcastProgress(epId, dur, dur)
        podcastEpisodeId = null
        podcastDurationMs = 0L
        podcastWasPlaying = false
    }

    private fun pollPodcastProgress(idle: Boolean, posSec: Double) {
        val cur = queue.getOrNull(index)
        val isPod = cur != null && isPodcastContext() && isPodcastId(cur.song.id)
        if (!isPod) {
            if (podcastEpisodeId != null) {
                flushPodcastProgress()
                podcastEpisodeId = null
                podcastDurationMs = 0L
                podcastWasPlaying = false
            }
            return
        }
        val epId = cur!!.song.id
        if (epId != podcastEpisodeId) {
            flushPodcastProgress()
            podcastEpisodeId = epId
            podcastDurationMs = 0L
            podcastWasPlaying = false
            podcastProgressMeter.reset()
        }
        val engineDuration = durationMs
        if (engineDuration > 0) podcastDurationMs = engineDuration
        val duration = podcastDurationMs.coerceAtLeast(0)
        val pos = (posSec * 1000).toLong().coerceAtLeast(0)
        val playing = trackActive && !engine.isPaused && !idle
        if (playing) {
            if (podcastProgressMeter.due(epId)) sendPodcastProgress(epId, pos, duration)
        } else if (podcastWasPlaying) {
            sendPodcastProgress(epId, pos, duration)
        }
        podcastWasPlaying = playing
    }

    private var playbackContext: PlaybackContext? = null
    private var fetchingContinuation = false
    private val wavePolicy = WaveQueuePolicy()
    private val shuffleCycle = ShuffleCycle()
    /** Запрещённые в этой сессии id — чтобы prefetch не успел вернуть трек до записи кэша. */
    private val excludedSongIds: MutableSet<String> = java.util.concurrent.ConcurrentHashMap.newKeySet()

    // --- Uyku zamanlayıcı (Android Media3PlayerController ile birebir eş sözleşme) ---
    private val _sleepTimer = MutableStateFlow(SleepTimerState())
    override val sleepTimer: StateFlow<SleepTimerState> = _sleepTimer
    private var sleepJob: Job? = null

    override fun startSleepTimer(preset: SleepTimerPreset) {
        sleepJob?.cancel()
        when (preset) {
            is SleepTimerPreset.Duration -> {
                val totalMs = preset.minutes * 60_000L
                _sleepTimer.value = SleepTimerState(active = true, preset = preset, remainingMs = totalMs)
                sleepJob = scope.launch {
                    val end = nowMs() + totalMs
                    while (true) {
                        val remaining = end - nowMs()
                        if (remaining <= 0) { fireSleepTimer(); break }
                        _sleepTimer.value = SleepTimerState(active = true, preset = preset, remainingMs = remaining)
                        delay(1000)
                    }
                }
            }
            // Bound presetler: parça/kuyruk bitişi poll döngüsü + advance()'te tetiklenir
            SleepTimerPreset.EndOfTrack, SleepTimerPreset.EndOfQueue ->
                _sleepTimer.value = SleepTimerState(active = true, preset = preset, remainingMs = null)
        }
    }

    override fun cancelSleepTimer() {
        sleepJob?.cancel()
        sleepJob = null
        _sleepTimer.value = SleepTimerState()
    }

    /** Tetiklendi: çalmayı duraklat, zamanlayıcıyı temizle. */
    private fun fireSleepTimer() {
        sleepJob?.cancel()
        sleepJob = null
        _sleepTimer.value = SleepTimerState()
        engine.setPaused(true)
        spare?.setPaused(true)
        syncState()
    }

    /** Giden parça için Navidrome submit kuralı (Android paritesi: yarı/4dk ya da doğal bitiş). */
    private fun submitScrobbleIfDue(naturalEnd: Boolean) {
        val t = queue.getOrNull(index) ?: return
        if (isPodcastId(t.song.id) || isPodcastContext()) return
        if (shouldSubmitScrobble(t.song.duration, positionMs, naturalEnd)) {
            val id = t.song.id
            scope.launch { runCatching { musicRepository.scrobble(id, submission = true) } }
        }
    }

    private fun djAllowed() = canMixWave(
        waveDj.value, playbackContext, shuffle, repeat == RepeatMode.ONE, sleepTimer.value.preset,
    )

    private fun cancelMix(switching: Boolean = false) {
        val job = djJob ?: return
        job.cancel()
        if (switching && djNextUid != null) engine.command("stop")
        djJob = null
        djNextUid = null
        spare?.command("stop")
        engine.setMixGain(1.0)
    }

    private fun maybeMix() {
        if (djJob != null || !trackActive || !djAllowed() || engine.isPaused || !engine.readyForMix) return
        val factory = secondDeck ?: return
        val duration = durationMs
        if (duration < DJ_PREPARE_MS || duration - positionMs !in DJ_MIN_FADE_MS..DJ_PREPARE_MS) return
        val next = queue.getOrNull(index + 1) ?: return
        if (isPodcastId(next.song.id)) return
        // At most one attempt per track. Source failures leave ordinary advance() intact.
        djJob = scope.launch {
            val deck = runCatching { spare ?: factory().also { spare = it } }.getOrNull() ?: return@launch
            val id = next.song.id
            val url = try {
                val local = localFile(id)
                djLocal = local != null
                if (local == null && queueCore.isOffline()) return@launch
                djProxy = local == null && proxyFallbackEnabled()
                val kbps = quality.value.kbps
                local ?: musicRepository.streamUrl(id, kbps, kbps?.let { "mp3" })
                    .let { if (djProxy) withProxyStreamFlag(it) else it }
            } catch (_: Exception) {
                return@launch
            }
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            deck.setMixGain(0.0)
            deck.setMediaTitle(next.song.artist?.let { "$it — ${next.song.title}" } ?: next.song.title)
            if (!deck.preparePaused(url)) return@launch
            val fade = WaveDjFade()
            while (djAllowed() && queue.getOrNull(index + 1)?.uid == next.uid) {
                if (engine.isIdle) return@launch // Only natural EOF may take ownership below.
                val paused = engine.isPaused || !engine.readyForMix
                if (fade.started && deck.isPaused != paused) deck.setPaused(paused)
                if (!paused) {
                    val keep = fade.update(
                        remainingMs = durationMs - positionMs,
                        ready = deck.readyForMix && deck.durationSec * 1000 >= DJ_PREPARE_MS,
                        playing = deck.readyForMix && deck.positionSec > 0,
                    ) { deck.setPaused(false) }
                    if (!keep) break
                    if (fade.started) {
                        engine.setMixGain(fade.outgoing)
                        deck.setMixGain(fade.incoming)
                        if (fade.incoming > 0) djNextUid = next.uid
                    }
                }
                delay(if (fade.started) DJ_TICK_MS else 100L)
            }
            deck.command("stop")
            engine.setMixGain(1.0)
            djNextUid = null
        }
    }

    private fun finishMix(): Boolean {
        val next = queue.getOrNull(index + 1) ?: return false
        val deck = spare ?: return false
        if (!djAllowed() || djNextUid != next.uid || !deck.readyForMix) return false
        djJob?.cancel()
        djJob = null
        djNextUid = null
        spare = engine
        engine = deck
        deck.setMixGain(1.0)
        deck.setPaused(false)
        playbackGeneration++
        index++
        currentSkipAttempts = 0
        currentIsLocal = djLocal
        currentUsedProxy = djProxy
        currentStartMs = positionMs
        loadedAtMs = nowMs()
        trackActive = true
        warmAhead()
        scope.launch { runCatching { musicRepository.scrobble(next.song.id, submission = false) } }
        saveQueue()
        return true
    }

    init { startPolling() }

    private fun startPolling() {
        // Parça bitişi + durum senkronu: mpv idle'a düştüyse ve parça
        // gerçekten başlamıştı → sıradakine geç
        scope.launch {
            while (true) {
                val now = nowMs()
                val idle = engine.isIdle
                if (trackActive || awaitingStart) {
                    val buffering = engine.isBuffering
                    metrics.sample(!idle && engine.positionSec > 0 && !buffering,
                        trackActive && !idle && buffering, engine.isPaused)
                }
                val pos = engine.positionSec
                val stalled = trackActive && !idle && !engine.isPaused && engine.isBuffering
                stalledSince = if (stalled) stalledSince ?: now else null
                if (stalled && now - (stalledSince ?: now) >= 8_000 && !currentUsedProxy &&
                    !currentIsLocal && !isPodcastContext()
                ) {
                    currentStartMs = (pos * 1000).toLong().coerceAtLeast(0)
                    trackActive = false
                    retryWithProxyOrSkip("поток остановился")
                } else if (trackActive && idle && now - loadedAtMs > 3000) {
                    trackActive = false
                    metrics.end()
                    listenMeter.end(true)
                    meterPlaying = false
                    meterTrackId = null
                    if (isPodcastContext()) completePodcastEpisode()
                    // Doğal bitiş = scrobble submission (Navidrome kuralı)
                    submitScrobbleIfDue(naturalEnd = true)
                    // "Parça bitince dur": doğal bitişte tetikle, ilerletme
                    val st = _sleepTimer.value
                    if (st.active && st.preset == SleepTimerPreset.EndOfTrack) {
                        cancelMix()
                        fireSleepTimer()
                    } else if (!finishMix()) {
                        cancelMix()
                        advance()
                    }
                } else if (awaitingStart && !engine.isPaused) {
                    val elapsed = now - loadedAtMs
                    if (pos > 0.5) {
                        awaitingStart = false
                        trackActive = true
                        warmAhead()
                    } else if (idle && elapsed >= idleGraceMs) {
                        retryWithProxyOrSkip("mpv вернулся в idle до старта")
                    } else if (!idle && elapsed >= startupTimeoutMs) {
                        retryWithProxyOrSkip("трек не начал играть за ${elapsed / 1000} с")
                    }
                } else if (!idle && pos > 0.5) {
                    trackActive = true
                }
                if (!idle) maybeMix()
                trackListenMeter(idle, pos)
                pollPodcastProgress(idle, pos)
                syncState()
                maybeContinueEndless()
                if (queue.isNotEmpty() && now - lastSaveMs > 10_000) saveQueue()
                delay(if (awaitingStart) minOf(100L, pollIntervalMs) else pollIntervalMs)
            }
        }
    }

    private fun saveQueue() {
        lastSaveMs = nowMs()
        val songs = queue.map { it.song }
        val i = index
        val pos = positionMs
        val label = _contextLabel.value
        scope.launch {
            queueCore.persist(songs, i, pos, label, playbackContext, _endless.value, shuffle)
        }
    }

    private var primedUrl: String? = null

    /** В пустом плеере mpv может накопить начало без звука и без скробблинга. */
    fun primeWave(id: String) {
        scope.launch {
            if (queue.isNotEmpty() || !engine.isIdle || localFile(id) != null || queueCore.isOffline()) return@launch
            val q = quality.value
            val direct = runCatching { musicRepository.streamUrl(id, q.kbps, q.kbps?.let { "mp3" }) }
                .getOrNull() ?: return@launch
            val url = if (proxyFallbackEnabled()) withProxyStreamFlag(direct) else direct
            if (queue.isNotEmpty() || !engine.isIdle || playbackGeneration != 0L) return@launch
            engine.setPaused(true)
            val separator = if ('?' in url) "&" else "?"
            if (engine.command("loadfile", "${url}${separator}prefetch=1") >= 0) primedUrl = url
        }
    }

    // Restore edilen konum: ilk play/toggle'da kaldığı yerden başlasın (bkz. togglePlayPause)
    @Volatile
    private var pendingResumeMs = 0L

    /** Uygulama açılışında kuyruğu geri getirir — bilinçli olarak ÇALMAZ. */
    fun restoreQueue() {
        scope.launch {
            val saved = queueCore.restore() ?: return@launch
            if (queue.isNotEmpty()) return@launch
            val restored = saved.songs.map { it.toQueueTrack() }
            if (queue.isNotEmpty() || queueGeneration != 0L) return@launch
            queue.addAll(restored)
            index = saved.index.coerceIn(0, queue.size - 1)
            if (primedUrl != null) {
                engine.command("stop")
                primedUrl = null
            }
            pendingResumeMs = saved.positionMs
            _contextLabel.value = saved.contextLabel
            playbackContext = saved.context
            _currentContext.value = saved.context
            _endless.value = saved.endless
            shuffle = saved.shuffle
            syncState()
        }
    }

    private fun syncState() {
        _state.value = PlayerUiState(
            currentTrack = queue.getOrNull(index),
            isPlaying = queue.isNotEmpty() && index >= 0 && !engine.isPaused && !engine.isIdle && !engine.isBuffering,
            isBuffering = awaitingStart || (trackActive && engine.isBuffering),
            shuffle = shuffle,
            repeat = repeat,
            queue = queue.toList(),
            currentIndex = index,
        )
    }

    private var shuffle = false
    private var repeat = RepeatMode.OFF

    private suspend fun Song.toQueueTrack(): QueueTrack = QueueTrack(
        uid = UUID.randomUUID().toString(),
        song = this,
        artworkUrl = runCatching { musicRepository.coverArtUrl(coverArt, 1200) }.getOrNull(),
    )

    private fun playAt(i: Int, skipAttempts: Int = 0, startMs: Long = 0L, useProxy: Boolean = false) {
        val requestedQueue = queueGeneration
        scope.launch {
            if (requestedQueue != queueGeneration) return@launch
            val track = queue.getOrNull(i) ?: return@launch
            if (!useProxy) {
                val clickedAt = pendingClick?.takeIf { it.first == track.uid }?.second
                pendingClick = null
                metrics.begin(playbackContext, clickedAt ?: PlaybackMetrics.monotonicMs())
            }
            if (podcastEpisodeId != null) flushPodcastProgress()
            podcastProgressMeter.reset()
            podcastEpisodeId = null
            podcastDurationMs = 0L
            podcastWasPlaying = false
            cancelMix(switching = true)
            _playbackError.value = null
            val podcast = isPodcastId(track.song.id) || isPodcastContext()
            val effectiveStartMs = if (podcast && startMs <= 0L) track.song.resumePositionMs else startMs
            val gen = ++playbackGeneration
            index = i
            if (shuffle) shuffleCycle.noteStarted(track.uid)
            currentSkipAttempts = skipAttempts
            currentStartMs = effectiveStartMs
            stalledSince = null
            awaitingStart = false
            trackActive = false
            engine.setSpeed(if (isPodcastContext()) _playbackSpeed.value else 1.0f)
            val local = runCatching { localFile(track.song.id) }.getOrNull()
            val offline = runCatching { queueCore.isOffline() }.getOrDefault(false)
            // Offline modda indirilmemiş parça atlanır (en çok kuyruk boyu deneme)
            if (local == null && offline) {
                if (podcast) {
                    _playbackError.value = "Выпуск недоступен офлайн"
                    syncState()
                    return@launch
                }
                skipUnplayable("offline: трек не скачан")
                return@launch
            }
            val q = quality.value
            currentIsLocal = local != null
            val proxy = local == null && if (podcast) useProxy else (useProxy || proxyFallbackEnabled())
            currentUsedProxy = proxy
            val url = try {
                local ?: musicRepository.streamUrl(track.song.id, q.kbps, if (q.kbps != null) "mp3" else null)
                    .let { if (proxy) withProxyStreamFlag(it) else it }
            } catch (e: Exception) {
                if (gen == playbackGeneration) {
                    if (podcast) {
                        retryWithProxyOrSkip("не удалось получить ссылку: ${e.message ?: e.javaClass.simpleName}")
                    } else {
                        skipUnplayable("не удалось получить ссылку: ${e.message ?: e.javaClass.simpleName}")
                    }
                }
                return@launch
            }
            if (gen != playbackGeneration) return@launch
            loadedAtMs = nowMs()
            awaitingStart = true
            trackActive = false
            try {
                // loadfile'dan ÖNCE: yeni akış ses sunucusuna doğru başlıkla açılsın
                engine.setMediaTitle(
                    track.song.artist?.let { "$it — ${track.song.title}" } ?: track.song.title,
                )
                val resumePrimed = primedUrl == url && !engine.isIdle && engine.isPaused && engine.durationSec > 0
                primedUrl = null
                if (resumePrimed) {
                    engine.setPaused(false)
                } else if (!engine.play(url)) {
                    awaitingStart = false
                    retryWithProxyOrSkip("mpv отклонил loadfile")
                    return@launch
                }
            } catch (e: Exception) {
                if (gen == playbackGeneration) {
                    awaitingStart = false
                    retryWithProxyOrSkip("ошибка mpv: ${e.message ?: e.javaClass.simpleName}")
                }
                return@launch
            }
            syncState()
            // Kaldığın yerden: dosya yüklenince (durationSec>0) hedef konuma ara
            if (effectiveStartMs > 0) {
                var waited = 0L
                while (waited < 6000 && engine.durationSec <= 0.0) {
                    if (gen != playbackGeneration) return@launch
                    delay(100)
                    waited += 100
                }
                if (gen != playbackGeneration) return@launch
                engine.seekTo(effectiveStartMs / 1000.0)
            }
            if (gen != playbackGeneration) return@launch
            if (!podcast) runCatching { musicRepository.scrobble(track.song.id, submission = false) }
            syncState()
            saveQueue()
        }
    }

    /**
     * Прямой CDN не открылся — пробуем тот же трек через серверный proxy=1 один раз.
     * Маршрут сбрасывается через десять минут или при смене сети.
     */
    private fun retryWithProxyOrSkip(reason: String) {
        val currentSongId = queue.getOrNull(index)?.song?.id
        val podcast = isPodcastContext() || isPodcastId(currentSongId)
        if (!currentIsLocal && !currentUsedProxy) {
            metrics.retry()
            if (!podcast) markProxyFallback()
            if (index in queue.indices) {
                playAt(
                    index,
                    skipAttempts = currentSkipAttempts,
                    startMs = currentStartMs,
                    useProxy = true,
                )
                return
            }
        }
        if (podcast) {
            playbackGeneration++
            awaitingStart = false
            trackActive = false
            engine.command("stop")
            _playbackError.value = "Не удалось воспроизвести выпуск"
            syncState()
            return
        }
        skipUnplayable(reason)
    }

    /**
     * A track that could not be resolved/opened, or stayed silent past the startup timeout,
     * is skipped so the stream continues. Tries are capped by queue size to avoid an endless loop.
     */
    private fun skipUnplayable(reason: String) {
        metrics.end(failed = true)
        val failedIndex = index
        val attempts = currentSkipAttempts
        awaitingStart = false
        trackActive = false
        engine.command("stop")
        val maxSkips = minOf(queue.size, MAX_CONSECUTIVE_PLAYBACK_ERRORS)
        val next = if (attempts + 1 < maxSkips) {
            nextIndexAfterFailure(failedIndex)
        } else {
            null
        }
        if (next == null) {
            playbackGeneration++
            _playbackError.value =
                com.ozgen.navicloud.i18n.I18n.strings.playerPlaybackError
            syncState()
            return
        }
        queue.getOrNull(failedIndex)?.let { failed ->
            println("DMU: пропускаем трек «${failed.song.title}»: $reason")
        }
        playAt(next, skipAttempts = attempts + 1, startMs = 0L)
    }

    private fun nextIndexAfterFailure(failedIndex: Int): Int? {
        if (queue.size <= 1) return null
        if (shuffle) {
            val currentUid = queue.getOrNull(failedIndex)?.uid
            return shuffleCycle.nextIndex(queue.map { it.uid }, currentUid)
        }
        if (failedIndex + 1 < queue.size) return failedIndex + 1
        if (repeat == RepeatMode.ALL || _endless.value) return 0
        return null
    }

    /** Parça bitti: repeat/shuffle kurallarına göre sıradakini seç. */
    private fun advance() {
        if (queue.isEmpty()) return
        if (isPodcastContext()) {
            val next = podcastAdvanceIndex(index, queue.size, 1)
            if (next == null) {
                syncState()
                return
            }
            playAt(next, startMs = queue.getOrNull(next)?.song?.resumePositionMs ?: 0L)
            return
        }
        val next: Int? = when {
            repeat == RepeatMode.ONE -> index
            shuffle && queue.size > 1 ->
                shuffleCycle.nextIndex(queue.map { it.uid }, queue.getOrNull(index)?.uid)
            index + 1 < queue.size -> index + 1
            repeat == RepeatMode.ALL -> 0
            else -> {
                // "Kuyruk bitince dur"
                val st = _sleepTimer.value
                if (st.active && st.preset == SleepTimerPreset.EndOfQueue) fireSleepTimer()
                syncState()
                return // kuyruk bitti
            }
        }
        if (next == null) {
            syncState()
            return
        }
        playAt(next)
    }

    /**
     * Wave: resolve the next tracks while the current one plays. Cold source lookup is
     * 4-13 s; a warm link is ~10 ms, so pressing "next" has no silence between tracks.
     */
    private fun warmAhead() {
        if (isPodcastContext() || !trackActive || shuffle) return
        val ids = warmAheadIds(queue.map { it.song.id }, index)
        if (ids.isEmpty()) return
        scope.launch { queueCore.warm(ids) }
    }

    private fun continuationContext(): PlaybackContext? =
        playbackContext.continuationFor(queue.getOrNull(index)?.song?.artistId)

    /** Обрезает старую проигранную часть очереди, не трогая текущий трек и хвост. */
    private fun trimQueuePrefix() {
        val drop = queuePrefixToDrop(queue.size, index)
        if (drop <= 0) return
        repeat(drop) { queue.removeAt(0) }
        index = (index - drop).coerceAtLeast(0)
    }

    /** Endless: kuyruğun sonuna yaklaşınca bağlama uygun şarkılarla besle. */
    private fun maybeContinueEndless() {
        if (isPodcastContext()) return
        if (playbackContext is PlaybackContext.Wave) {
            ensureWavePrefetch()
            appendWaveBufferIfNeeded()
            return
        }
        if (!_endless.value || fetchingContinuation) return
        if (queue.isEmpty() || index < queue.size - 3) return
        fetchingContinuation = true
        scope.launch {
            try {
                val existing = queue.map { it.song.id }.toSet()
                val ctx = continuationContext()
                val fetched = queueCore.fetchContinuation(ctx, 20, existing)
                // Favorites loop: repeated ids are intended on the second pass; other contexts filter.
                val candidates = (if (ctx is PlaybackContext.Favorites) fetched
                    else fetched.filter { it.id !in existing }).take(20)
                if (ctx is PlaybackContext.Favorites &&
                    continuationContext() !is PlaybackContext.Favorites
                ) return@launch
                if (candidates.isNotEmpty()) {
                    val wasAtEnd = index >= queue.lastIndex
                    queue.addAll(candidates.map { it.toQueueTrack() })
                    trimQueuePrefix()
                    syncState()
                    warmAhead()
                    // The previous track ended while the refill was still in flight:
                    // continue with the appended chunk instead of staying stopped.
                    if (wasAtEnd && engine.isIdle) advance()
                }
            } finally {
                fetchingContinuation = false
            }
        }
    }

    /** Сразу после старта куска волны просим следующий в фоне. */
    private fun ensureWavePrefetch() {
        val wave = playbackContext as? PlaybackContext.Wave ?: return
        if (!_endless.value || queue.isEmpty()) return
        val queueIds = queue.map { it.song.id }
        scope.launch {
            val offline = runCatching { queueCore.isOffline() }.getOrDefault(false)
            val ready = wavePolicy.prefetchIfNeeded(wave, queueIds, offline) { ctx, exclude, chunk ->
                val fetched = queueCore.fetchContinuation(ctx, chunk, exclude)
                val blocked = excludedSongIds +
                    runCatching { musicRepository.dislikedIds() }.getOrDefault(emptySet())
                fetched.filterNot { it.id in blocked }
            }
            if (ready) appendWaveBufferIfNeeded()
        }
    }

    /** Подклеивает буфер у конца активного куска (≤3 трека до конца). */
    private fun appendWaveBufferIfNeeded() {
        if (playbackContext !is PlaybackContext.Wave || !_endless.value) return
        if (queue.isEmpty()) return
        if (!wavePolicy.hasBuffer()) {
            if (index >= queue.lastIndex && engine.isIdle && !wavePolicy.isInFlight()) {
                ensureWavePrefetch()
            }
            return
        }
        if (!wavePolicy.shouldAppend(queue.size, index)) return
        val blocked = excludedSongIds.toSet()
        wavePolicy.purge(blocked)
        val existing = queue.map { it.song.id }.toSet()
        val allowExisting = (playbackContext as? PlaybackContext.Wave)?.station != null
        val songs = wavePolicy.takeBuffer(existing, allowExisting).filterNot { it.id in blocked }
        if (songs.isEmpty()) {
            ensureWavePrefetch()
            return
        }
        val generation = wavePolicy.currentGeneration()
        scope.launch {
            val tracks = songs.map { it.toQueueTrack() }
            if (wavePolicy.currentGeneration() != generation || playbackContext !is PlaybackContext.Wave) {
                return@launch
            }
            val wasAtEnd = index >= queue.lastIndex
            queue.addAll(tracks)
            trimQueuePrefix()
            syncState()
            warmAhead()
            if (wasAtEnd && engine.isIdle) advance()
            ensureWavePrefetch()
        }
    }

    override fun play(songs: List<Song>, startIndex: Int, context: PlaybackContext?, contextLabel: String?, startPositionMs: Long) {
        val clickedAt = PlaybackMetrics.monotonicMs()
        scope.launch {
            val generation = ++queueGeneration
            playbackGeneration++
            wavePolicy.reset()
            shuffleCycle.reset()
            cancelMix(switching = true)
            playbackContext = context
            _currentContext.value = context
            _contextLabel.value = contextLabel
            // Wave is endless radio: starting it turns autoplay on by itself.
            _endless.value = endlessAfterPlay(_endless.value, context)
            val playable = queueCore.filterForOffline(songs)
            if (generation != queueGeneration) return@launch
            if (playable.isEmpty()) {
                if (songs.isNotEmpty()) println("TOAST: " + com.ozgen.navicloud.i18n.I18n.strings.playerOfflineNoDownloads)
                return@launch
            }
            val target = playbackStartIndex(songs, playable, startIndex)
            val tracks = playable.map { QueueTrack(UUID.randomUUID().toString(), it, null) }
            queue.clear()
            queue.addAll(tracks)
            _playbackError.value = null
            if (context !is PlaybackContext.Podcast) engine.setSpeed(1.0f)
            val startMs = if (context is PlaybackContext.Podcast && startPositionMs <= 0L) {
                playable.getOrNull(target)?.resumePositionMs ?: 0L
            } else {
                startPositionMs
            }
            pendingClick = tracks[target].uid to clickedAt
            playAt(target, startMs = startMs)
            ensureWavePrefetch()
            // Обложки не задерживают loadfile. Сохраняем идентификаторы при перемещении.
            scope.launch covers@{
                val artwork = mutableMapOf<String, String>()
                for (entry in tracks) {
                    if (generation != queueGeneration) return@covers
                    val cover = entry.song.coverArt ?: continue
                    val url = runCatching { musicRepository.coverArtUrl(cover, 1200) }.getOrNull()
                    if (url != null) artwork[entry.uid] = url
                }
                if (generation == queueGeneration && artwork.isNotEmpty()) {
                    queue.replaceAll { it.copy(artworkUrl = artwork[it.uid] ?: it.artworkUrl) }
                    syncState()
                }
            }
        }
    }

    override fun playNext(songs: List<Song>) = enqueue(songs, next = true)
    override fun addToQueue(songs: List<Song>) = enqueue(songs, next = false)

    private fun enqueue(songs: List<Song>, next: Boolean) {
        scope.launch {
            val playable = queueCore.filterForOffline(songs)
            if (playable.isEmpty()) return@launch
            val tracks = playable.map { it.toQueueTrack() }
            if (queue.isEmpty()) {
                queue.addAll(tracks)
                playAt(0)
            } else {
                if (next) queue.addAll(index + 1, tracks) else queue.addAll(tracks)
                syncState()
            }
        }
    }

    override fun togglePlayPause() {
        scope.launch {
            // mpv idle = dosya yüklü değil (restore sonrası ya da kuyruk sonu): pause bayrağını
            // çevirmek hiçbir şey çalmaz — çalmayı GERÇEKTEN başlat (restore konumundan devam).
            // Bug, RC-2 uçtan uca testinde bulundu: restart sonrası play tuşu ölüydü.
            if (queue.isEmpty()) return@launch
            if (engine.isIdle && queue.getOrNull(index) != null) {
                val resume = pendingResumeMs
                pendingResumeMs = 0L
                playAt(index, startMs = resume)
            } else {
                val pause = !engine.isPaused
                engine.setPaused(pause)
                if (pause) spare?.setPaused(true)
                if (!pause && awaitingStart) loadedAtMs = nowMs()
            }
            syncState()
        }
    }

    override fun seekTo(positionMs: Long) {
        scope.launch { metrics.seek() }
        engine.seekTo(positionMs / 1000.0)
        scope.launch { cancelMix() }
        if (isPodcastContext()) {
            val epId = queue.getOrNull(index)?.song?.id ?: return
            if (isPodcastId(epId)) {
                sendPodcastProgress(epId, positionMs, podcastDurationMs.takeIf { it > 0 } ?: durationMs)
            }
        }
    }

    override fun skipNext() {
        scope.launch {
            if (isPodcastContext()) {
                val next = podcastAdvanceIndex(index, queue.size, 1) ?: return@launch
                flushPodcastProgress()
                playAt(next, startMs = queue.getOrNull(next)?.song?.resumePositionMs ?: 0L)
                return@launch
            }
            submitScrobbleIfDue(naturalEnd = false)
            advance()
        }
    }

    override fun skipPrevious() {
        scope.launch {
            if (isPodcastContext()) {
                if (positionMs > 3000) {
                    engine.seekTo(0.0)
                    return@launch
                }
                val prev = podcastAdvanceIndex(index, queue.size, -1) ?: return@launch
                flushPodcastProgress()
                playAt(prev, startMs = queue.getOrNull(prev)?.song?.resumePositionMs ?: 0L)
                return@launch
            }
            cancelMix()
            if (positionMs > 3000 || index <= 0) engine.seekTo(0.0)
            else { submitScrobbleIfDue(naturalEnd = false); playAt(index - 1) }
        }
    }

    override fun seekToQueueItem(index: Int) {
        scope.launch { submitScrobbleIfDue(naturalEnd = false); playAt(index) }
    }

    private fun indexOfUid(uid: String): Int? =
        queue.indexOfFirst { it.uid == uid }.takeIf { it >= 0 }

    override fun seekToUid(uid: String) {
        scope.launch { indexOfUid(uid)?.let { submitScrobbleIfDue(naturalEnd = false); playAt(it) } }
    }

    override fun removeQueueItemByUid(uid: String) {
        scope.launch {
            val i = indexOfUid(uid) ?: return@launch
            val removingCurrent = i == index
            queue.removeAt(i)
            if (i < index) index--
            when {
                queue.isEmpty() -> stopInternal()
                removingCurrent -> playAt(index.coerceIn(0, queue.size - 1))
                else -> syncState()
            }
        }
    }

    override fun excludeSong(songId: String) {
        excludedSongIds.add(songId)
        scope.launch {
            wavePolicy.purge(setOf(songId))
            val removedUids = queue.filter { it.song.id == songId }.map { it.uid }.toSet()
            if (removedUids.isEmpty()) {
                syncState()
                return@launch
            }
            val currentUid = queue.getOrNull(index)?.uid
            val wasCurrent = currentUid != null && currentUid in removedUids
            if (wasCurrent) submitScrobbleIfDue(naturalEnd = false)

            val oldIndex = index
            val remaining = queue.withIndex().filterNot { it.value.uid in removedUids }
            queue.clear()
            queue.addAll(remaining.map { it.value })

            if (!wasCurrent) {
                val keptCurrent = queue.indexOfFirst { it.uid == currentUid }
                index = if (keptCurrent >= 0) keptCurrent else oldIndex.coerceIn(0, (queue.size - 1).coerceAtLeast(0))
                syncState()
                saveQueue()
                return@launch
            }

            cancelMix()
            engine.command("stop")
            playbackGeneration++
            trackActive = false
            awaitingStart = false

            val shufflePosition = if (shuffle && queue.isNotEmpty()) {
                shuffleCycle.nextIndex(queue.map { it.uid }, null)
            } else null
            val nextPosition = shufflePosition
                ?: remaining.indexOfFirst { (original, _) -> original > oldIndex }
                    .takeIf { it >= 0 }
                ?: if (repeat == RepeatMode.ALL) {
                    remaining.indexOfFirst { (original, _) -> original < oldIndex }.takeIf { it >= 0 }
                } else null
            if (nextPosition != null) {
                playAt(nextPosition)
                return@launch
            }

            val buffered = wavePolicy.takeBuffer(emptySet())
                .filterNot { it.id in excludedSongIds }
            if (buffered.isNotEmpty()) {
                queue.addAll(buffered.map { it.toQueueTrack() })
                playAt(0)
                ensureWavePrefetch()
                return@launch
            }
            if (queue.isEmpty() && playbackContext is PlaybackContext.Wave && _endless.value) {
                refillWaveFromScratch()
                return@launch
            }
            if (queue.isEmpty()) {
                stopInternal()
                return@launch
            }
            index = queue.lastIndex
            syncState()
            saveQueue()
        }
    }

    /** Очередь волны опустела после дизлайка: одним запросом берём свежий кусок. */
    private fun refillWaveFromScratch() {
        val wave = playbackContext as? PlaybackContext.Wave ?: return
        wavePolicy.reset()
        scope.launch {
            val offline = runCatching { queueCore.isOffline() }.getOrDefault(false)
            if (offline) {
                stopInternal()
                return@launch
            }
            val blocked = excludedSongIds + runCatching { musicRepository.dislikedIds() }.getOrDefault(emptySet())
            val fetched = runCatching {
                queueCore.fetchContinuation(wave, 50, blocked)
            }.getOrDefault(emptyList()).filterNot { it.id in blocked }
            if (!queue.isEmpty() || playbackContext != wave) return@launch
            if (fetched.isEmpty()) {
                stopInternal()
                return@launch
            }
            queue.addAll(fetched.map { it.toQueueTrack() })
            playAt(0)
            ensureWavePrefetch()
        }
    }

    override fun moveQueueItemUidTo(uid: String, target: Int) {
        scope.launch { moveUidInternal(uid, target) }
    }

    private fun moveUidInternal(uid: String, target: Int) {
        val from = indexOfUid(uid) ?: return
        val to = target.coerceIn(0, queue.size - 1)
        if (from == to) return
        val item = queue.removeAt(from)
        queue.add(to, item)
        index = when {
            from == index -> to
            from < index && to >= index -> index - 1
            from > index && to <= index -> index + 1
            else -> index
        }
        syncState()
    }

    override fun playNextByUid(uid: String) {
        scope.launch {
            val from = indexOfUid(uid) ?: return@launch
            var target = index + 1
            if (from < target) target--
            moveUidInternal(uid, target.coerceIn(0, queue.size - 1))
        }
    }

    override fun toggleShuffle() {
        scope.launch {
            shuffle = !shuffle
            shuffleCycle.reset()
            if (shuffle) shuffleCycle.noteStarted(queue.getOrNull(index)?.uid)
            syncState()
        }
    }

    override fun cycleRepeat() {
        scope.launch {
            repeat = when (repeat) {
                RepeatMode.OFF -> RepeatMode.ALL
                RepeatMode.ALL -> RepeatMode.ONE
                RepeatMode.ONE -> RepeatMode.OFF
            }
            syncState()
        }
    }

    override fun toggleEndless() {
        scope.launch {
            _endless.value = !_endless.value
            maybeContinueEndless()
        }
    }

    override fun stop() {
        scope.launch { stopInternal() }
    }

    private fun stopInternal() {
        queueGeneration++
        cancelSleepTimer()
        cancelMix()
        if (podcastEpisodeId != null) flushPodcastProgress()
        primedUrl = null
        engine.command("stop")
        engine.setSpeed(1.0f)
        playbackGeneration++
        wavePolicy.reset()
        queue.clear()
        index = -1
        trackActive = false
        awaitingStart = false
        podcastEpisodeId = null
        podcastDurationMs = 0L
        podcastWasPlaying = false
        _playbackError.value = null
        metrics.end()
        pendingClick = null
        playbackContext = null
        _currentContext.value = null
        _contextLabel.value = null
        scope.launch { queueCore.clearPersisted() }
        syncState()
    }

    override fun requestExpand() { _expandRequests.value++ }
}

/** Снимок остаётся в памяти, читается только после отказа CDN. */
private fun networkSnapshot(): Set<String>? = runCatching {
    java.net.NetworkInterface.getNetworkInterfaces().toList()
        .filter { it.isUp && !it.isLoopback }
        .flatMap { iface -> iface.inetAddresses.toList().map { "${iface.index}/${it.hostAddress}" } }
        .toSet().ifEmpty { null }
}.getOrNull()
