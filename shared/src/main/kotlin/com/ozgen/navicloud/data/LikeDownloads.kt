package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.Song
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * «Лайк = скачивание», одинаково на Android и десктопе.
 *
 *  - лайк → через [delayMs] трек ставится в очередь на скачивание;
 *  - снятие лайка → отменяем ожидание, обрываем загрузку и удаляем файл;
 *  - снятие лайка во время скачивания → загрузка прекращается;
 *  - при запуске клиента [syncMissing] докачивает любимое, которого нет локально.
 *
 * Так управление одно: «любимое» живёт на сервере, а каждое устройство при старте
 * доводит свой офлайн-набор до этого списка.
 */
class LikeDownloads(
    private val downloads: DownloadsPort,
    private val delayMs: Long = 2_000L,
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.Default),
) {
    private sealed interface Event {
        data class Liked(val song: Song) : Event
        data class Unliked(val songId: String) : Event
        data class Sync(val songs: List<Song>) : Event
    }

    private val events = Channel<Event>(Channel.UNLIMITED)
    /** Эти словари трогает только корутина-приёмник — гонок нет. */
    private val pending = mutableMapOf<String, Job>()
    private val enqueued = mutableSetOf<String>()

    init {
        scope.launch {
            for (event in events) {
                when (event) {
                    is Event.Liked -> {
                        val id = event.song.id
                        enqueued.add(id)
                        pending.remove(id)?.cancel()
                        pending[id] = scope.launch {
                            delay(delayMs)
                            downloads.enqueue(listOf(event.song))
                        }
                    }
                    is Event.Unliked -> {
                        val id = event.songId
                        enqueued.remove(id)
                        pending.remove(id)?.cancel()
                        downloads.cancel(id)
                        scope.launch { runCatching { downloads.delete(id) } }
                    }
                    is Event.Sync -> {
                        // add() вернёт true только для новых: повторный синк не задвоит очередь.
                        val missing = event.songs.filter { enqueued.add(it.id) }
                        if (missing.isNotEmpty()) downloads.enqueue(missing)
                    }
                }
            }
        }
    }

    /** Вызывается после успешной смены лайка. Не блокирует UI. */
    fun onChanged(song: Song, starred: Boolean) {
        events.trySend(if (starred) Event.Liked(song) else Event.Unliked(song.id))
    }

    /**
     * Сверка при запуске: любимое, которого нет на устройстве, — в очередь.
     * [have] — уже скачанные id (их не трогаем).
     */
    fun syncMissing(starred: List<Song>, have: Set<String>) {
        // ОТКЛЮЧЕНО 2026-12-08: массовый серверный резолв стримов ломает БД (fd-баг,
        // инцидент dmu.db header corruption). Скачивание — вручную (меню трека /
        // альбом / плейлист). Включить, когда починят сервер.
        @Suppress("UNUSED_VARIABLE")
        val missing = starred.filter { it.id !in have }
    }
}
