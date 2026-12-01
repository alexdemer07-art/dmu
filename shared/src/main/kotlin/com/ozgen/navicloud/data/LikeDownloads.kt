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
 * «Лайк = скачивание» — правило Dmu, одинаковое на Android и десктопе.
 *
 *  - лайк → через [delayMs] трек ставится в очередь на скачивание;
 *  - снятие лайка → отменяем ожидание, обрываем текущую загрузку и удаляем файл;
 *  - снятие лайка во время скачивания → загрузка прекращается.
 *
 * Задержка гасит быстрый «лайк-анлайк»: сеть не трогаем, если человек передумал
 * в течение двух секунд. События обрабатываются в одном корутинном цикле (actor),
 * поэтому общий `pending` не гоняется между потоками.
 */
class LikeDownloads(
    private val downloads: DownloadsPort,
    private val delayMs: Long = 2_000L,
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.Default),
) {
    private sealed interface Event {
        data class Liked(val song: Song) : Event
        data class Unliked(val songId: String) : Event
    }

    private val events = Channel<Event>(Channel.UNLIMITED)
    /** Только корутина-приёмник ниже трогает этот словарь. */
    private val pending = mutableMapOf<String, Job>()

    init {
        scope.launch {
            for (event in events) {
                when (event) {
                    is Event.Liked -> {
                        val id = event.song.id
                        pending.remove(id)?.cancel()
                        pending[id] = scope.launch {
                            delay(delayMs)
                            downloads.enqueue(listOf(event.song))
                        }
                    }
                    is Event.Unliked -> {
                        val id = event.songId
                        pending.remove(id)?.cancel()
                        downloads.cancel(id)
                        scope.launch { runCatching { downloads.delete(id) } }
                    }
                }
            }
        }
    }

    /** Вызывается после успешной смены лайка. Не блокирует UI. */
    fun onChanged(song: Song, starred: Boolean) {
        events.trySend(if (starred) Event.Liked(song) else Event.Unliked(song.id))
    }
}
