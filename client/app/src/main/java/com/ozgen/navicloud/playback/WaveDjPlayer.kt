package com.ozgen.navicloud.playback

import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/** The session stays on the outgoing player until Media3 reports a natural transition. */
internal class WaveDjPlayer(
    private var current: ExoPlayer,
    private val createDeck: () -> ExoPlayer,
    private val enabled: (Player) -> Boolean,
    private val promote: (ExoPlayer) -> Unit,
) : Player.Listener {
    private var incoming: ExoPlayer? = null
    private var fade = WaveDjFade()
    private var attempted = false
    private var volume = 1f

    fun start(scope: CoroutineScope) {
        current.addListener(this)
        scope.launch(Dispatchers.Main) {
            while (isActive) {
                tick()
                delay(when {
                    !current.isPlaying || incoming == null -> 500L
                    fade.started -> DJ_TICK_MS
                    else -> 100L
                })
            }
        }
    }

    private fun tick() {
        if (!enabled(current)) {
            cancel()
            attempted = false
            return
        }
        if (!current.isPlaying) return
        val duration = current.duration
        val remaining = duration - current.currentPosition
        val nextIndex = current.currentMediaItemIndex + 1
        if (duration < DJ_PREPARE_MS || remaining > DJ_PREPARE_MS || nextIndex >= current.mediaItemCount) {
            cancel()
            attempted = false
            return
        }
        val next = current.getMediaItemAt(nextIndex)
        if (incoming == null) {
            if (attempted || remaining < DJ_MIN_FADE_MS || isPodcastId(next.mediaId)) return
            attempted = true
            volume = current.volume
            incoming = runCatching { createDeck() }.getOrNull() ?: return
            incoming?.apply {
                this.volume = 0f
                setMediaItem(next)
                prepare()
            }
        }
        val deck = incoming ?: return
        if (deck.playerError != null || deck.currentMediaItem?.queueUid() != next.queueUid()) {
            cancel()
            return
        }
        val keep = fade.update(
            remainingMs = remaining,
            ready = deck.playbackState == Player.STATE_READY && deck.duration >= DJ_PREPARE_MS,
            playing = deck.isPlaying,
            start = deck::play,
        )
        if (!keep) {
            cancel()
        } else if (fade.started) {
            current.volume = volume * fade.outgoing.toFloat()
            deck.volume = volume * fade.incoming.toFloat()
        }
    }

    override fun onIsPlayingChanged(isPlaying: Boolean) {
        if (fade.started) incoming?.playWhenReady = isPlaying
    }

    override fun onPositionDiscontinuity(
        oldPosition: Player.PositionInfo,
        newPosition: Player.PositionInfo,
        reason: Int,
    ) {
        attempted = false
        val deck = incoming ?: return
        if (reason != Player.DISCONTINUITY_REASON_AUTO_TRANSITION ||
            !enabled(current) || !deck.isPlaying || fade.incoming == 0.0 ||
            deck.currentMediaItem?.queueUid() != newPosition.mediaItem?.queueUid()
        ) {
            // A skip (even to the very same song) uses the normal queue from 0:00.
            cancel()
            return
        }
        incoming = null
        fade = WaveDjFade()
        val previous = current
        previous.removeListener(this)
        // Preserve queue edits made during the fade without reloading the audible item.
        val index = newPosition.mediaItemIndex
        val queue = List(previous.mediaItemCount) { previous.getMediaItemAt(it) }
        deck.addMediaItems(0, queue.take(index))
        deck.addMediaItems(queue.drop(index + 1))
        deck.repeatMode = previous.repeatMode
        previous.volume = 0f
        previous.setAudioAttributes(previous.audioAttributes, false)
        deck.setAudioAttributes(deck.audioAttributes, true)
        deck.volume = volume
        current = deck
        promote(deck)
        deck.addListener(this)
        // Finish dispatching the old track's listen/scrobble events before releasing it.
        android.os.Handler(previous.applicationLooper).post { previous.release() }
    }

    private fun cancel() {
        val deck = incoming ?: return
        incoming = null
        fade = WaveDjFade()
        deck.pause()
        current.volume = volume
        deck.release()
    }

    fun close() {
        current.removeListener(this)
        cancel()
    }
}
