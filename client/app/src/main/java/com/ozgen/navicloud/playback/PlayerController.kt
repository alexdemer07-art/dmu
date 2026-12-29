package com.ozgen.navicloud.playback

import android.content.ComponentName
import android.content.Context
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken
import androidx.core.net.toUri
import com.ozgen.navicloud.audio.SleepTimerPreset
import com.ozgen.navicloud.audio.SleepTimerState
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.DownloadRepository
import com.ozgen.navicloud.data.MusicRepository
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.withContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.guava.await
import kotlinx.coroutines.launch
import javax.inject.Inject
import javax.inject.Singleton

/**
 * [PlayerController]'ın Media3 implementasyonu — Android'de arkadaki
 * MediaSessionService'e MediaController ile bağlanır. Media3 tipleri bu
 * sınıfın dışına çıkmaz; UI'a [QueueTrack]/[PlayerUiState] verilir.
 */
@Singleton
class Media3PlayerController @Inject constructor(
    @ApplicationContext private val context: Context,
    private val musicRepository: MusicRepository,
    private val downloads: DownloadRepository,
    private val servers: com.ozgen.navicloud.data.ServerRepository,
    private val downloadDao: com.ozgen.navicloud.data.db.DownloadDao,
    private val settings: com.ozgen.navicloud.data.SettingsRepository,
    private val queueCore: QueueCore,
) : PlayerController {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)

    private val _controller = MutableStateFlow<MediaController?>(null)
    val controller: StateFlow<MediaController?> = _controller
    private val metrics = PlaybackMetrics("android")
    private val attempts = PlaybackAttemptTracker()
    private val queueBuilds = QueueBuildTracker()
    private val buildingQueue: Boolean get() = queueBuilds.isBuilding
    private var pendingClick: Long? = null
    private var errorStreak = 0
    private var playJob: kotlinx.coroutines.Job? = null

    private val _state = MutableStateFlow(PlayerUiState())
    override val state: StateFlow<PlayerUiState> = _state

    private val _playbackSpeed = MutableStateFlow(1.0f)
    override val playbackSpeed: StateFlow<Float> = _playbackSpeed
    private val _playbackError = MutableStateFlow<String?>(null)
    override val playbackError: StateFlow<String?> = _playbackError

    private val podcastProgressMeter = PodcastProgressMeter(intervalMs = 15_000L)
    private var podcastEpisodeId: String? = null
    private var podcastDurationMs: Long = 0L
    private var podcastLastPosMs: Long = 0L
    private var podcastWasPlaying = false

    private fun isPodcastContext(): Boolean = playbackContext is PlaybackContext.Podcast

    override fun setSpeed(speed: Float) {
        val clamped = clampPodcastSpeed(speed)
        _playbackSpeed.value = clamped
        if (isPodcastContext()) {
            _controller.value?.setPlaybackParameters(
                androidx.media3.common.PlaybackParameters(clamped)
            )
        }
    }

    override fun retryFailedPlayback() {
        _playbackError.value = null
        val c = _controller.value ?: return
        if (c.mediaItemCount == 0) return
        c.prepare()
        c.play()
    }

    private fun reportPodcastProgress(episodeId: String, positionMs: Long, durationMs: Long) {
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
        reportPodcastProgress(epId, positionOverride ?: podcastLastPosMs, podcastDurationMs)
    }

    private fun completePodcastEpisode() {
        val epId = podcastEpisodeId ?: _state.value.currentTrack?.song?.id ?: return
        val dur = podcastDurationMs.takeIf { it > 0 } ?: ((_state.value.currentTrack?.song?.duration ?: 0) * 1000L)
        reportPodcastProgress(epId, dur, dur)
        podcastEpisodeId = null
        podcastDurationMs = 0L
        podcastLastPosMs = 0L
        podcastWasPlaying = false
    }

    private fun pollPodcastProgress() {
        val c = _controller.value ?: return
        val track = _state.value.currentTrack
        val isPod = track != null && (isPodcastContext() || isPodcastId(track.song.id))
        if (!isPod) {
            if (podcastEpisodeId != null) {
                flushPodcastProgress()
                podcastEpisodeId = null
                podcastDurationMs = 0L
                podcastLastPosMs = 0L
                podcastWasPlaying = false
            }
            return
        }
        val epId = track!!.song.id
        if (epId != podcastEpisodeId) {
            flushPodcastProgress()
            podcastEpisodeId = epId
            podcastDurationMs = ((track.song.duration ?: 0) * 1000L).coerceAtLeast(0L)
            podcastLastPosMs = 0L
            podcastWasPlaying = false
            podcastProgressMeter.reset()
        }
        val dur = c.duration.takeIf { it > 0 } ?: ((track.song.duration ?: 0) * 1000L)
        if (dur > 0) podcastDurationMs = dur
        val pos = c.currentPosition.coerceAtLeast(0L)
        podcastLastPosMs = pos
        val playing = c.isPlaying
        if (playing) {
            if (podcastProgressMeter.due(epId)) {
                reportPodcastProgress(epId, pos, podcastDurationMs)
            }
        } else if (podcastWasPlaying) {
            reportPodcastProgress(epId, pos, podcastDurationMs)
        }
        podcastWasPlaying = playing
    }

    // --- Uyku zamanlayıcı (saf app mantığı; motora dokunmaz) ---
    private val _sleepTimer = MutableStateFlow(SleepTimerState())
    override val sleepTimer: StateFlow<SleepTimerState> = _sleepTimer
    private var sleepJob: kotlinx.coroutines.Job? = null

    override fun startSleepTimer(preset: SleepTimerPreset) {
        sleepJob?.cancel()
        when (preset) {
            is SleepTimerPreset.Duration -> {
                val totalMs = preset.minutes * 60_000L
                _sleepTimer.value = SleepTimerState(active = true, preset = preset, remainingMs = totalMs)
                sleepJob = scope.launch {
                    val end = System.currentTimeMillis() + totalMs
                    while (true) {
                        val remaining = end - System.currentTimeMillis()
                        if (remaining <= 0) { fireSleepTimer(); break }
                        _sleepTimer.value = SleepTimerState(active = true, preset = preset, remainingMs = remaining)
                        kotlinx.coroutines.delay(1000)
                    }
                }
            }
            // Bound presetler: player olaylarında tetiklenir (onMediaItemTransition/STATE_ENDED)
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
        _controller.value?.pause()
    }

    init {
        scope.launch {
            val token = SessionToken(context, ComponentName(context, PlaybackService::class.java))
            val mediaController = MediaController.Builder(context, token).buildAsync().await()
            mediaController.addListener(object : Player.Listener {
                override fun onEvents(player: Player, events: Player.Events) {
                    if (player.playbackState == Player.STATE_READY) _playbackError.value = null
                    val uid = player.currentMediaItem?.queueUid()
                    if (uid == null) {
                        metrics.end()
                        attempts.reset()
                    } else if (attempts.onCurrentItem(uid, player.playWhenReady)) {
                        metrics.begin(playbackContext, pendingClick ?: PlaybackMetrics.monotonicMs())
                        pendingClick = null
                    }
                    if (player.playWhenReady || events.contains(Player.EVENT_PLAY_WHEN_READY_CHANGED)) {
                        metrics.sample(player.isPlaying, player.playbackState == Player.STATE_BUFFERING,
                            !player.playWhenReady)
                    }
                    syncState(player)
                    if (events.containsAny(Player.EVENT_IS_PLAYING_CHANGED, Player.EVENT_MEDIA_ITEM_TRANSITION) &&
                        player.isPlaying) warmAhead()
                    maybeContinueEndless(player)
                    if (events.containsAny(
                            Player.EVENT_TIMELINE_CHANGED,
                            Player.EVENT_MEDIA_ITEM_TRANSITION,
                            Player.EVENT_IS_PLAYING_CHANGED,
                        )
                    ) {
                        scheduleQueueSave()
                    }
                }

                // "Parça bitince dur": çalan parça doğal biterse (auto/repeat
                // geçişi) duraklat. Son parçaysa AUTO geçiş olmaz → STATE_ENDED.
                override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
                    if (reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO &&
                        (isPodcastContext() || isPodcastId(mediaItem?.mediaId))
                    ) {
                        completePodcastEpisode()
                        val resume = mediaItem?.toSong()?.resumePositionMs ?: 0L
                        if (resume > 0) _controller.value?.seekTo(resume)
                    }
                    val st = _sleepTimer.value
                    if (st.active && st.preset == SleepTimerPreset.EndOfTrack &&
                        (reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO ||
                            reason == Player.MEDIA_ITEM_TRANSITION_REASON_REPEAT)
                    ) {
                        fireSleepTimer()
                    }
                }

                // "Kuyruk bitince dur" (+ tek parçalık EndOfTrack) → kuyruk sonu.
                override fun onPlaybackStateChanged(playbackState: Int) {
                    if (playbackState == Player.STATE_READY) errorStreak = 0
                    if (playbackState != Player.STATE_ENDED) return
                    if (isPodcastContext()) {
                        val c = _controller.value
                        if (c != null && c.mediaItemCount > 0) {
                            completePodcastEpisode()
                            c.seekTo(0, 0L)
                            c.prepare()
                            c.play()
                            return
                        }
                    }
                    val st = _sleepTimer.value
                    if (st.active &&
                        (st.preset == SleepTimerPreset.EndOfQueue ||
                            st.preset == SleepTimerPreset.EndOfTrack)
                    ) {
                        fireSleepTimer()
                    }
                }

                // Direct CDN is unreachable (mobile network / CDN block): retry
                // only the current track through the server proxy once. Never walk
                // or rewrite the whole queue here: a huge queue used to turn one
                // network error into thousands of media-item transitions.
                override fun onPlayerError(error: PlaybackException) {
                    val c = _controller.value ?: return
                    val current = c.currentMediaItem ?: return
                    val currentUri = current.localConfiguration?.uri?.toString().orEmpty()
                    val podcast = isPodcastContext() || isPodcastId(current.mediaId)
                    val isNetworkError = error.errorCode in 2000..2999
                    val canRetryProxy = currentUri.startsWith("http") && !isProxiedStreamUrl(currentUri) &&
                        (podcast || !settings.streamRoute.useProxy())
                    if (podcast) {
                        if (canRetryProxy) {
                            val pos = c.currentPosition.coerceAtLeast(0L)
                            val idx = c.currentMediaItemIndex
                            if (isNetworkError) settings.streamRoute.markFailure()
                            attempts.markRetryReplacement()
                            c.replaceMediaItem(
                                idx,
                                current.buildUpon()
                                    .setUri(withProxyStreamFlag(currentUri).toUri())
                                    .build(),
                            )
                            c.seekTo(idx, pos)
                            c.prepare()
                            c.play()
                            return
                        }
                        _playbackError.value = "Не удалось воспроизвести выпуск"
                        c.pause()
                        return
                    }
                    when (
                        playbackErrorAction(
                            isNetworkError = isNetworkError,
                            canRetryProxy = canRetryProxy,
                            consecutiveErrors = errorStreak,
                            queueSize = c.mediaItemCount,
                        )
                    ) {
                        PlaybackErrorAction.RETRY_VIA_PROXY -> {
                            val pos = c.currentPosition.coerceAtLeast(0L)
                            metrics.retry()
                            val idx = c.currentMediaItemIndex
                            if (isNetworkError) settings.streamRoute.markFailure()
                            if (!settings.streamRoute.useProxy()) {
                                // Одиночная ошибка формата не меняет маршрут для всей очереди.
                                attempts.markRetryReplacement()
                                c.replaceMediaItem(idx, current.buildUpon()
                                    .setUri(withProxyStreamFlag(currentUri).toUri()).build())
                            }
                            c.seekTo(idx, pos)
                            c.prepare()
                            c.play()
                        }
                        PlaybackErrorAction.PAUSE -> {
                            metrics.end(failed = true)
                            attempts.reset()
                            errorStreak = 0
                            _playbackError.value = com.ozgen.navicloud.i18n.I18n.strings.playerPlaybackError
                            c.pause()
                        }
                        PlaybackErrorAction.SKIP_NEXT -> {
                            metrics.end(failed = true)
                            val next = c.currentMediaItemIndex + 1
                            if (next >= c.mediaItemCount) {
                                errorStreak = 0
                                _playbackError.value = com.ozgen.navicloud.i18n.I18n.strings.playerPlaybackError
                                c.pause()
                            } else {
                                errorStreak++
                                attempts.clearReplacement()
                                c.seekTo(next, 0L)
                                c.prepare()
                                c.play()
                            }
                        }
                    }
                }
            })
            _controller.value = mediaController
            syncState(mediaController)
            restorePersistedQueue(mediaController)
            observeOfflineMode(mediaController)
            // Pozisyonu da kaybetmemek için periyodik kayıt
            while (true) {
                kotlinx.coroutines.delay(10_000)
                if (mediaController.mediaItemCount > 0) saveQueueNow()
            }
        }
        scope.launch {
            while (true) {
                kotlinx.coroutines.delay(1000)
                pollPodcastProgress()
            }
        }
    }

    /**
     * Offline moda geçilince mevcut kuyruğu offline'a uygun hale getirir:
     *  - indirilmemiş şarkılar kuyruktan atılır,
     *  - indirilmiş ama STREAM URL'li kalmış şarkılar (kuyruk offline'dan önce
     *    kurulduğu için) yerel dosya URL'iyle değiştirilir — offline'da tek bayt
     *    bile ağ trafiği olmaz.
     */
    private fun observeOfflineMode(c: MediaController) {
        scope.launch {
            settings.offlineMode.collect { offline ->
                if (!offline) return@collect
                val ids = downloads.downloadedIds.first().toSet()
                for (i in c.mediaItemCount - 1 downTo 0) {
                    val item = c.getMediaItemAt(i)
                    if (item.mediaId !in ids) {
                        c.removeMediaItem(i)
                    } else {
                        val uri = item.localConfiguration?.uri?.toString()
                        if (uri == null || !uri.startsWith("file")) {
                            val local = downloads.localFile(item.mediaId)
                            if (local != null) {
                                c.replaceMediaItem(i, item.buildUpon().setUri(local.toUri()).build())
                            }
                        }
                    }
                }
            }
        }
    }

    private var saveJob: kotlinx.coroutines.Job? = null

    private fun scheduleQueueSave() {
        saveJob?.cancel()
        saveJob = scope.launch {
            kotlinx.coroutines.delay(1000)
            saveQueueNow()
        }
    }

    private suspend fun saveQueueNow() {
        val c = _controller.value ?: return
        if (buildingQueue || c.mediaItemCount == 0) return
        val songs = (0 until c.mediaItemCount).map { i -> c.getMediaItemAt(i).toSong() }
        if (songs.any { isPodcastId(it.id) }) return
        queueCore.persist(
            songs,
            c.currentMediaItemIndex,
            c.currentPosition,
            _contextLabel.value,
            playbackContext,
            _endless.value,
            c.shuffleModeEnabled,
        )
    }

    private suspend fun restorePersistedQueue(c: MediaController) {
        if (c.mediaItemCount > 0 || playJob != null) return
        runCatching {
            val saved = queueCore.restore() ?: return
            val items = queueItems(saved.songs)
            if (playJob != null || c.mediaItemCount > 0 || items.isEmpty()) return
            _contextLabel.value = saved.contextLabel
            playbackContext = saved.context
            _currentContext.value = saved.context
            _endless.value = saved.endless
            c.shuffleModeEnabled = saved.shuffle
            c.setMediaItems(items, saved.index.coerceIn(0, items.size - 1), saved.positionMs)
            // Не открываем старый стрим до явного возобновления.
        }
    }

    private fun MediaItem.toQueueTrack() = QueueTrack(
        uid = queueUid(),
        song = toSong(),
        artworkUrl = mediaMetadata.artworkUri?.toString(),
    )

    private fun syncState(player: Player) {
        _state.value = PlayerUiState(
            currentTrack = player.currentMediaItem?.toQueueTrack(),
            isPlaying = player.isPlaying,
            isBuffering = player.playbackState == Player.STATE_BUFFERING,
            shuffle = player.shuffleModeEnabled,
            repeat = when (player.repeatMode) {
                Player.REPEAT_MODE_ONE -> RepeatMode.ONE
                Player.REPEAT_MODE_ALL -> RepeatMode.ALL
                else -> RepeatMode.OFF
            },
            queue = List(player.mediaItemCount) { player.getMediaItemAt(it).toQueueTrack() },
            currentIndex = player.currentMediaItemIndex,
        )
    }

    override val positionMs: Long get() = _controller.value?.currentPosition ?: 0L
    override val durationMs: Long get() = _controller.value?.duration?.coerceAtLeast(0) ?: 0L

    /** Aktif akış kalitesi (codec rozetinde 'transcode' göstergesi için de kullanılır). */
    override val streamQuality = settings.streamQuality
        .stateIn(scope, kotlinx.coroutines.flow.SharingStarted.Eagerly, com.ozgen.navicloud.data.StreamQuality.RAW)

    /** Prefers the downloaded local file; falls back to an authenticated stream URL. */
    private suspend fun Song.toItem(): MediaItem {
        val localUri = downloads.localFile(id)?.toUri()?.toString()
        val uri = localUri ?: run {
            val q = settings.streamQuality.first()
            musicRepository.streamUrl(id, q.kbps, if (q.kbps != null) "mp3" else null)
        }
        // Full-width player art on 1080p screens — 600px looked soft
        val art = runCatching { musicRepository.coverArtUrl(coverArt, 1200) }.getOrNull()
        return toMediaItem(streamUrl = uri, artworkUrl = art)
    }

    /** Один снимок сервера и загрузок на весь хвост очереди вместо запросов Room на каждую песню. */
    private suspend fun queueItems(
        songs: List<Song>, proxy: Boolean = false,
    ): List<MediaItem> = withContext(Dispatchers.IO) {
        if (songs.isEmpty()) return@withContext emptyList()
        val client = servers.activeClient()
        val quality = settings.streamQuality.first()
        val local = downloadDao.observeAll(client.server.id).first().associateBy { it.songId }
        val offline = queueCore.isOffline()
        songs.mapNotNull { song ->
            ensureActive()
            val file = local[song.id]?.let { java.io.File(it.filePath) }?.takeIf { it.isFile }
            val uri = when {
                file != null -> file.toUri().toString()
                offline -> return@mapNotNull null
                isPodcastId(song.id) -> client.podcastStreamUrl(song.id)
                else -> client.streamUrl(song.id, quality.kbps, quality.kbps?.let { "mp3" })
                    .let { if (proxy) withProxyStreamFlag(it) else it }
            }
            song.toMediaItem(uri, song.coverArt?.let { client.coverArtUrl(it, 1200) })
        }
    }

    /** Offline modda yalnız indirilenler çalınır; hiçbiri yoksa kullanıcıya söylenir. */
    private suspend fun filterForOffline(songs: List<Song>): List<Song> {
        val filtered = queueCore.filterForOffline(songs)
        if (filtered.size == songs.size) return songs
        if (filtered.isEmpty() && songs.isNotEmpty()) {
            android.widget.Toast.makeText(
                context,
                com.ozgen.navicloud.i18n.I18n.strings.playerOfflineNoDownloads,
                android.widget.Toast.LENGTH_SHORT,
            ).show()
        }
        return filtered
    }

    // Queue header's "Şuradan çalınıyor: X" label
    private val _contextLabel = MutableStateFlow<String?>(null)
    override val contextLabel: StateFlow<String?> = _contextLabel

    // What's playing right now — collection pages flip their play button to pause
    private val _currentContext = MutableStateFlow<PlaybackContext?>(null)
    override val currentContext: StateFlow<PlaybackContext?> = _currentContext

    override fun play(
        songs: List<Song>,
        startIndex: Int,
        context: PlaybackContext?,
        contextLabel: String?,
        startPositionMs: Long,
    ) {
        val clickedAt = PlaybackMetrics.monotonicMs()
        wavePolicy.reset()
        playbackContext = context
        _currentContext.value = context
        _contextLabel.value = contextLabel
        errorStreak = 0
        _playbackError.value = null
        // Wave is endless radio: starting it turns autoplay on by itself.
        _endless.value = endlessAfterPlay(_endless.value, context)
        attempts.clearReplacement()
        playJob?.cancel()
        playJob = scope.launch {
            val controller = _controller.filterNotNull().first()
            val playable = filterForOffline(songs)
            if (playable.isEmpty()) return@launch
            // Filtre sonrası başlangıç şarkısını koru
            val effectiveIndex = playbackStartIndex(songs, playable, startIndex)
            val selected = playable[effectiveIndex].toItem()
            ensureActive()
            val startMs = if (context is PlaybackContext.Podcast && startPositionMs <= 0L) {
                playable.getOrNull(effectiveIndex)?.resumePositionMs ?: 0L
            } else {
                pendingClick = clickedAt
                startPositionMs.coerceAtLeast(0L)
            }
            queueBuilds.enter()
            try {
                controller.setPlaybackParameters(
                    androidx.media3.common.PlaybackParameters(
                        if (context is PlaybackContext.Podcast) _playbackSpeed.value else 1.0f
                    )
                )
                controller.setMediaItem(selected, startMs)
                controller.prepare()
                controller.play()
                // Добавление с обеих сторон не переоткрывает текущий источник.
                // Следуем маршруту выбранной песни, не фиксируя настройку повторно для каждого трека.
                val proxy = isProxiedStreamUrl(selected.localConfiguration?.uri?.toString().orEmpty())
                val tail = queueItems(playable.drop(effectiveIndex + 1), proxy)
                if (controller.currentMediaItem?.queueUid() != selected.queueUid()) return@launch
                if (tail.isNotEmpty()) controller.addMediaItems(tail)
                val prefix = queueItems(playable.take(effectiveIndex), proxy)
                if (prefix.isNotEmpty() && controller.mediaItemCount > 0) controller.addMediaItems(0, prefix)
            } finally {
                queueBuilds.exit()
            }
            maybeContinueEndless(controller)
            if (controller.isPlaying) warmAhead()
        }
    }

    override fun playNext(songs: List<Song>) = enqueue(songs, next = true)
    override fun addToQueue(songs: List<Song>) = enqueue(songs, next = false)

    private fun enqueue(songs: List<Song>, next: Boolean) {
        scope.launch {
            val playable = filterForOffline(songs)
            if (playable.isEmpty()) return@launch
            val items = queueItems(playable)
            _controller.value?.run {
                if (mediaItemCount == 0) {
                    setMediaItems(items)
                    prepare()
                    play()
                } else if (next) {
                    addMediaItems(currentMediaItemIndex + 1, items)
                } else {
                    addMediaItems(items)
                }
            }
        }
    }

    override fun togglePlayPause() {
        _controller.value?.run {
            if (isPlaying) {
                pause()
            } else {
                if (playbackState == Player.STATE_IDLE || _playbackError.value != null) {
                    _playbackError.value = null
                    prepare()
                }
                play()
            }
        }
    }

    override fun seekTo(positionMs: Long) {
        metrics.seek()
        _controller.value?.seekTo(positionMs)
        if (isPodcastContext()) {
            val epId = _state.value.currentTrack?.song?.id ?: return
            if (isPodcastId(epId)) {
                val dur = podcastDurationMs.takeIf { it > 0 } ?: durationMs
                scope.launch { musicRepository.reportPodcastProgress(epId, positionMs.coerceAtLeast(0), dur) }
            }
        }
    }

    override fun skipNext() {
        val c = _controller.value ?: return
        if (isPodcastContext()) {
            val next = podcastAdvanceIndex(c.currentMediaItemIndex, c.mediaItemCount, 1) ?: return
            flushPodcastProgress()
            c.seekTo(next, 0L)
            return
        }
        c.seekToNextMediaItem()
    }

    override fun skipPrevious() {
        val c = _controller.value ?: return
        if (isPodcastContext()) {
            if (c.currentPosition > 3000) {
                c.seekTo(0L)
                return
            }
            val prev = podcastAdvanceIndex(c.currentMediaItemIndex, c.mediaItemCount, -1) ?: return
            flushPodcastProgress()
            c.seekTo(prev, 0L)
            return
        }
        c.seekToPrevious()
    }

    override fun seekToQueueItem(index: Int) { _controller.value?.seekTo(index, 0L) }

    // UID-based queue ops: UI closures can freeze stale indices (remember'd
    // callbacks), but an item's UID never lies. Always resolve at call time.
    private fun indexOfUid(uid: String): Int? {
        val c = _controller.value ?: return null
        repeat(c.mediaItemCount) { i ->
            if (c.getMediaItemAt(i).queueUid() == uid) return i
        }
        return null
    }

    override fun seekToUid(uid: String) {
        indexOfUid(uid)?.let { _controller.value?.seekTo(it, 0L) }
    }

    override fun removeQueueItemByUid(uid: String) {
        indexOfUid(uid)?.let { _controller.value?.removeMediaItem(it) }
    }

    override fun excludeSong(songId: String) {
        excludedSongIds.add(songId)
        scope.launch {
            wavePolicy.purge(setOf(songId))
            val c = _controller.value ?: return@launch
            val matching = (c.mediaItemCount - 1 downTo 0).filter { c.getMediaItemAt(it).mediaId == songId }
            if (matching.isEmpty()) return@launch
            for (i in matching) c.removeMediaItem(i)
            if (c.mediaItemCount == 0) {
                val context = playbackContext
                if (context is PlaybackContext.Wave && _endless.value) {
                    refillWaveFromScratch(context)
                } else {
                    stop()
                }
            }
        }
    }

    private fun refillWaveFromScratch(wave: PlaybackContext.Wave) {
        wavePolicy.reset()
        scope.launch {
            val offline = runCatching { queueCore.isOffline() }.getOrDefault(false)
            if (offline) {
                stop()
                return@launch
            }
            val blocked = excludedSongIds + runCatching { musicRepository.dislikedIds() }.getOrDefault(emptySet())
            val fetched = runCatching {
                queueCore.fetchContinuation(wave, 50, blocked)
            }.getOrDefault(emptyList()).filterNot { it.id in blocked }
            val c = _controller.value ?: return@launch
            if (c.mediaItemCount > 0 || playbackContext != wave) return@launch
            if (fetched.isEmpty()) {
                stop()
                return@launch
            }
            val items = queueItems(fetched)
            if (items.isEmpty() || c.mediaItemCount > 0 || playbackContext != wave) return@launch
            c.setMediaItems(items, 0, 0L)
            c.prepare()
            c.play()
            ensureWavePrefetch()
        }
    }

    override fun moveQueueItemUidTo(uid: String, target: Int) {
        val c = _controller.value ?: return
        val from = indexOfUid(uid) ?: return
        c.moveMediaItem(from, target.coerceIn(0, c.mediaItemCount - 1))
    }

    /** Moves the item right after the currently playing one. */
    override fun playNextByUid(uid: String) {
        val c = _controller.value ?: return
        val from = indexOfUid(uid) ?: return
        var target = c.currentMediaItemIndex + 1
        if (from < target) target--
        if (from != target) c.moveMediaItem(from, target.coerceIn(0, c.mediaItemCount - 1))
    }

    // Bildirimden gelen "player'ı aç" istekleri (MainActivity intent'i tetikler)
    private val _expandRequests = MutableStateFlow(0)
    override val expandRequests: StateFlow<Int> = _expandRequests
    override fun requestExpand() { _expandRequests.value++ }

    // Endless/autoplay switch — continuation logic hooks in here (playback context)
    private val _endless = MutableStateFlow(false)
    override val endless: StateFlow<Boolean> = _endless
    override fun toggleEndless() {
        _endless.value = !_endless.value
        _controller.value?.let { maybeContinueEndless(it) }
    }

    private var playbackContext: PlaybackContext? = null
    private var fetchingContinuation = false
    private val continuationChunk = 20
    private val wavePolicy = WaveQueuePolicy()
    /** Запрещённые в этой сессии id — чтобы prefetch не успел вернуть трек до записи кэша. */
    private val excludedSongIds: MutableSet<String> = java.util.concurrent.ConcurrentHashMap.newKeySet()

    /**
     * Endless: для волны — предзагрузка/подклейка кусков по 50 через [WaveQueuePolicy];
     * для остальных контекстов — прежний добор по 20 у конца очереди.
     */
    private fun maybeContinueEndless(player: Player) {
        if (buildingQueue || player.playbackState == Player.STATE_IDLE) return
        if (isPodcastContext()) return
        if (playbackContext is PlaybackContext.Wave) {
            ensureWavePrefetch()
            appendWaveBufferIfNeeded(player)
            return
        }
        if (!_endless.value || fetchingContinuation) return
        val generation = wavePolicy.currentGeneration()
        val count = player.mediaItemCount
        if (count == 0 || player.currentMediaItemIndex < count - 3) return
        fetchingContinuation = true
        scope.launch {
            try {
                val c = _controller.value ?: return@launch
                val existingIds = buildSet {
                    repeat(c.mediaItemCount) { add(c.getMediaItemAt(it).mediaId) }
                }
                val ctx = continuationContext()
                val fetched = queueCore.fetchContinuation(ctx, continuationChunk, existingIds)
                // Favorites loop: the second pass repeats ids already in the queue on purpose
                // (every queue item has its own uid); every other context still filters seen ids.
                val candidates = if (ctx is PlaybackContext.Favorites) fetched
                    else fetched.filter { it.id !in existingIds }
                if (ctx is PlaybackContext.Favorites &&
                    continuationContext() !is PlaybackContext.Favorites
                ) return@launch
                if (candidates.isNotEmpty()) {
                    val items = queueItems(candidates.take(continuationChunk))
                    if (generation != wavePolicy.currentGeneration() || items.isEmpty()) return@launch
                    val wasEnded = c.playbackState == Player.STATE_ENDED
                    val firstNew = c.mediaItemCount
                    c.addMediaItems(items)
                    val drop = queuePrefixToDrop(c.mediaItemCount, c.currentMediaItemIndex)
                    if (drop > 0) c.removeMediaItems(0, drop)
                    if (wasEnded) {
                        // Track ended while the refill was in flight: resume on the new chunk.
                        c.seekTo((firstNew - drop).coerceAtLeast(0), 0L)
                        c.play()
                    }
                    warmAhead()
                }
            } finally {
                fetchingContinuation = false
            }
        }
    }

    /** Сразу после старта куска просим следующий в фоне; ошибка не роняет плеер. */
    private fun ensureWavePrefetch() {
        val wave = playbackContext as? PlaybackContext.Wave ?: return
        if (!_endless.value) return
        val player = _controller.value ?: return
        if (player.mediaItemCount == 0) return
        val queueIds = List(player.mediaItemCount) { player.getMediaItemAt(it).mediaId }
        scope.launch {
            val offline = runCatching { queueCore.isOffline() }.getOrDefault(false)
            val ready = wavePolicy.prefetchIfNeeded(wave, queueIds, offline) { ctx, exclude, chunk ->
                val fetched = queueCore.fetchContinuation(ctx, chunk, exclude)
                val blocked = excludedSongIds +
                    runCatching { musicRepository.dislikedIds() }.getOrDefault(emptySet())
                fetched.filterNot { it.id in blocked }
            }
            if (ready) {
                _controller.value?.let { appendWaveBufferIfNeeded(it) }
            }
        }
    }

    /** Подклеивает готовый буфер, когда до конца активного куска осталось ≤3 трека. */
    private fun appendWaveBufferIfNeeded(player: Player) {
        if (playbackContext !is PlaybackContext.Wave || !_endless.value) return
        val count = player.mediaItemCount
        if (count == 0) return
        if (!wavePolicy.hasBuffer()) {
            if (player.playbackState == Player.STATE_ENDED && !wavePolicy.isInFlight()) {
                ensureWavePrefetch()
            }
            return
        }
        if (!wavePolicy.shouldAppend(count, player.currentMediaItemIndex)) return
        val blocked = excludedSongIds.toSet()
        wavePolicy.purge(blocked)
        val existingIds = buildSet { repeat(count) { add(player.getMediaItemAt(it).mediaId) } }
        val allowExisting = (playbackContext as? PlaybackContext.Wave)?.station != null
        val songs = wavePolicy.takeBuffer(existingIds, allowExisting).filterNot { it.id in blocked }
        if (songs.isEmpty()) {
            ensureWavePrefetch()
            return
        }
        val generation = wavePolicy.currentGeneration()
        scope.launch {
            val items = queueItems(songs)
            if (wavePolicy.currentGeneration() != generation || playbackContext !is PlaybackContext.Wave) {
                return@launch
            }
            val c = _controller.value ?: return@launch
            val wasEnded = c.playbackState == Player.STATE_ENDED
            val firstNew = c.mediaItemCount
            c.addMediaItems(items)
            val drop = queuePrefixToDrop(c.mediaItemCount, c.currentMediaItemIndex)
            if (drop > 0) c.removeMediaItems(0, drop)
            if (wasEnded) {
                // Кусок досчитался, пока трек уже доиграл: продолжаем с нового.
                c.seekTo((firstNew - drop).coerceAtLeast(0), 0L)
                c.play()
            }
            warmAhead()
            ensureWavePrefetch()
        }
    }

    /**
     * Wave: pre-resolve the next three sources while the current track plays.
     *
     * A cold source lookup costs 4-13 s (measured on the VPS); from cache it is ~10 ms. Without
     * this the listener presses "next" and sits in silence, which is exactly the thing that makes
     * a radio feel broken. The server caps the queue and yields to real clicks.
     */
    private fun warmAhead() {
        if (isPodcastContext()) return
        val player = _controller.value ?: return
        if (!player.isPlaying || player.shuffleModeEnabled) return
        val ids = warmAheadIds(
            queueIds = List(player.mediaItemCount) { player.getMediaItemAt(it).mediaId },
            currentIndex = player.currentMediaItemIndex,
        )
        if (ids.isEmpty()) return
        scope.launch { queueCore.warm(ids) }
    }

    /** Контекст дозаправки не подменяется играющим артистом: личная волна остаётся личной. */
    private fun continuationContext(): PlaybackContext? =
        playbackContext.continuationFor(_state.value.currentTrack?.song?.artistId)

    override fun toggleShuffle() {
        _controller.value?.run { shuffleModeEnabled = !shuffleModeEnabled }
    }

    /** Stop control: halts playback, clears the queue, closes the player UI (currentItem → null). */
    override fun stop() {
        playJob?.cancel()
        if (podcastEpisodeId != null) flushPodcastProgress()
        _controller.value?.run {
            setPlaybackParameters(androidx.media3.common.PlaybackParameters(1.0f))
            stop()
            clearMediaItems()
        }
        wavePolicy.reset()
        metrics.end()
        pendingClick = null
        attempts.reset()
        playbackContext = null
        _currentContext.value = null
        _contextLabel.value = null
        podcastEpisodeId = null
        podcastDurationMs = 0L
        podcastLastPosMs = 0L
        podcastWasPlaying = false
        _playbackError.value = null
        cancelSleepTimer()
        scope.launch { queueCore.clearPersisted() }
    }

    override fun cycleRepeat() {
        _controller.value?.run {
            repeatMode = when (repeatMode) {
                Player.REPEAT_MODE_OFF -> Player.REPEAT_MODE_ALL
                Player.REPEAT_MODE_ALL -> Player.REPEAT_MODE_ONE
                else -> Player.REPEAT_MODE_OFF
            }
        }
    }
}
