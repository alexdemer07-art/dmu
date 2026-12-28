package com.ozgen.navicloud.remote

import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.StreamQuality
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.playback.PlayerController
import com.ozgen.navicloud.playback.PlayerUiState
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals

@OptIn(ExperimentalCoroutinesApi::class)
class ActivePlayerControllerTest {
    private class FakePlayer : PlayerController {
        override val state = MutableStateFlow(PlayerUiState())
        override val contextLabel = MutableStateFlow<String?>(null)
        override val currentContext = MutableStateFlow<PlaybackContext?>(null)
        override val endless = MutableStateFlow(false)
        override val expandRequests = MutableStateFlow(0)
        override val streamQuality = MutableStateFlow(StreamQuality.RAW)
        override val playbackSpeed = MutableStateFlow(1.0f)
        override val playbackError = MutableStateFlow<String?>(null)
        override val positionMs: Long = 0L
        override val durationMs: Long = 0L
        var retries = 0

        override fun setSpeed(speed: Float) { playbackSpeed.value = speed }
        override fun retryFailedPlayback() { retries++ }
        override fun play(
            songs: List<Song>,
            startIndex: Int,
            context: PlaybackContext?,
            contextLabel: String?,
            startPositionMs: Long,
        ) {}
        override fun playNext(songs: List<Song>) {}
        override fun addToQueue(songs: List<Song>) {}
        override fun togglePlayPause() {}
        override fun seekTo(positionMs: Long) {}
        override fun skipNext() {}
        override fun skipPrevious() {}
        override fun seekToQueueItem(index: Int) {}
        override fun seekToUid(uid: String) {}
        override fun removeQueueItemByUid(uid: String) {}
        override fun moveQueueItemUidTo(uid: String, target: Int) {}
        override fun playNextByUid(uid: String) {}
        override fun excludeSong(songId: String) {}
        override fun toggleShuffle() {}
        override fun cycleRepeat() {}
        override fun toggleEndless() {}
        override fun stop() {}
        override fun requestExpand() {}
    }

    @Test
    fun `speed and podcast error are delegated to the active player`() = runTest {
        val local = FakePlayer()
        val active = ActivePlayerController(local, backgroundScope)
        runCurrent()

        active.setSpeed(1.5f)
        runCurrent()
        assertEquals(1.5f, local.playbackSpeed.value)
        assertEquals(1.5f, active.playbackSpeed.value)

        local.playbackError.value = "Не удалось воспроизвести выпуск"
        runCurrent()
        assertEquals("Не удалось воспроизвести выпуск", active.playbackError.value)

        active.retryFailedPlayback()
        assertEquals(1, local.retries)
    }
}
