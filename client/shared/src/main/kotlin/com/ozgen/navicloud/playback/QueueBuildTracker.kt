package com.ozgen.navicloud.playback

/**
 * Счётчик пересекающихся сборок очереди. Старый `play()` после отмены
 * вызывает `exit()` в своём `finally`, но не снимает флаг, пока собирает
 * новая задача: иначе `saveQueueNow()` сохранит недособранную очередь.
 */
class QueueBuildTracker {
    private var builds = 0

    val isBuilding: Boolean get() = builds > 0

    fun enter() {
        builds++
    }

    fun exit() {
        if (builds > 0) builds--
    }
}
