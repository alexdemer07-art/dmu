package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.playback.isPodcastId
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch

/**
 * «Лайк = скачивание», одинаково на Android и десктопе, но только пока человек
 * сам этого хочет: настройка «Скачивать лайкнутые треки» по умолчанию выключена.
 *
 * Флаг включён:
 *  - лайк → через [delayMs] трек ставится в очередь на скачивание;
 *  - снятие лайка → отменяем ожидание, обрываем загрузку и удаляем файл;
 *  - при запуске клиента [syncMissing] докачивает любимое, которого нет локально;
 *  - включили галочку → сразу докачиваем всё любимое (прошлые лайки не теряются).
 *
 * Флаг выключен:
 *  - лайк остаётся только на сервере, устройство не трогаем;
 *  - снятие лайка ничего не удаляет: файла, который ставил этот класс, и не было;
 *  - старт клиента и включение галочки ничего не ставят в очередь.
 *
 * «Волна», радио и обычное прослушивание живут отдельно — они стримят с сервера
 * и от этого класса не зависят.
 */
class LikeDownloads(
    private val downloads: DownloadsPort,
    private val enabled: StateFlow<Boolean> = MutableStateFlow(false),
    /** Все лайки с сервера — нужны, чтобы докачать их при включении галочки. */
    private val starred: suspend () -> List<Song> = { emptyList() },
    private val delayMs: Long = 2_000L,
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.Default),
) {
    /**
     * Снимок флага для обработчика событий. Отдельная корутина-наблюдатель
     * держит его свежим; гонка «переключил и сразу лайкнул» не страшна — такая
     * пара докачается при следующем старте.
     */
    @Volatile
    private var on: Boolean = enabled.value

    private sealed interface Event {
        data class Liked(val song: Song) : Event
        data class Unliked(val songId: String) : Event
        data class Sync(val songs: List<Song>) : Event

        /** Включили галочку: докачать всё любимое, чего нет на устройстве. */
        data object Fill : Event

        /** «Стереть всё»: очередь и записи уходят, координатор забывает свой набор. */
        data object Wipe : Event
    }

    private val events = Channel<Event>(Channel.UNLIMITED)
    /** Эти словари трогает только корутина-приёмник — гонок нет. */
    private val pending = mutableMapOf<String, Job>()
    private val enqueued = mutableSetOf<String>()

    init {
        scope.launch {
            enabled.collect { value ->
                val wasOn = on
                on = value
                if (value && !wasOn) events.trySend(Event.Fill)
            }
        }
        scope.launch {
            for (event in events) {
                when (event) {
                    is Event.Liked -> if (on) handleLiked(event.song)
                    is Event.Unliked -> if (on) handleUnliked(event.songId)
                    is Event.Sync -> if (on) handleSync(event.songs)
                    Event.Fill -> if (on) handleFill()
                    Event.Wipe -> handleWipe()
                }
            }
        }
    }

    /** Вызывается после успешной смены лайка. Не блокирует UI. */
    fun onChanged(song: Song, starred: Boolean) {
        // Подкасты никогда не автоскачиваются, даже при включённой галочке музыки.
        if (isPodcastId(song.id)) return
        events.trySend(if (starred) Event.Liked(song) else Event.Unliked(song.id))
    }

    /**
     * Сверка при запуске: любимое, которого нет на устройстве, — в очередь.
     * [have] — уже скачанные id (их не трогаем). При выключенной галочке — no-op.
     */
    fun syncMissing(starred: List<Song>, have: Set<String>) {
        if (!on) return
        val missing = starred.filter { it.id !in have && !isPodcastId(it.id) }
        if (missing.isNotEmpty()) events.trySend(Event.Sync(missing))
    }

    /**
     * «Выключил галочку → стёр скачанное». Зовётся после подтверждения в диалоге.
     * Стирание делает порт, а координатор забывает свой набор: иначе повторное
     * включение не поставило бы эти треки в очередь.
     */
    fun wipe() {
        events.trySend(Event.Wipe)
    }

    private fun handleLiked(song: Song) {
        val id = song.id
        enqueued.add(id)
        pending.remove(id)?.cancel()
        pending[id] = scope.launch {
            delay(delayMs)
            downloads.enqueue(listOf(song))
        }
    }

    private fun handleUnliked(songId: String) {
        enqueued.remove(songId)
        pending.remove(songId)?.cancel()
        downloads.cancel(songId)
        scope.launch { runCatching { downloads.delete(songId) } }
    }

    private fun handleSync(songs: List<Song>) {
        // add() вернёт true только для новых: повторный синк не задвоит очередь.
        val missing = songs.filter { enqueued.add(it.id) }
        if (missing.isNotEmpty()) downloads.enqueue(missing)
    }

    /** Первый запуск после включения галочки: всё любимое, чего нет на устройстве. */
    private suspend fun handleFill() {
        val all = runCatching { starred() }.getOrDefault(emptyList())
            .filter { !isPodcastId(it.id) }
        val have = runCatching { downloads.downloadedIds.first().toSet() }.getOrDefault(emptySet())
        handleSync(all.filter { it.id !in have })
    }

    private suspend fun handleWipe() {
        pending.values.forEach { it.cancel() }
        pending.clear()
        enqueued.clear()
        runCatching { downloads.wipeAll() }
    }
}
