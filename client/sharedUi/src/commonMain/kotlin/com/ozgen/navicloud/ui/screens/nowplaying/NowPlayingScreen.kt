package com.ozgen.navicloud.ui.screens.nowplaying

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.ozgen.navicloud.core.model.Lyrics
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.LikeDownloads
import com.ozgen.navicloud.data.MusicRepository
import com.ozgen.navicloud.playback.PlayerController
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

data class NowPlayingUiState(
    val starred: Boolean = false,
    val disliked: Boolean = false,
    val lyrics: Lyrics? = null,
    val lyricsLoading: Boolean = false,
)

/** Backs the persistent PlayerSheet (star/lyrics state + player access). */
class NowPlayingViewModel(
    private val repo: MusicRepository,
    val player: PlayerController,
    private val likeDownloads: LikeDownloads,
) : ViewModel() {
    private val _state = MutableStateFlow(NowPlayingUiState())
    val state: StateFlow<NowPlayingUiState> = _state

    private var lyricsForSongId: String? = null

    fun onSongChanged(mediaId: String?, starredExtra: Boolean) {
        _state.value = _state.value.copy(starred = starredExtra, disliked = false)
        // Состояние запрета читаем из локальной копии (сервер не умеет его отдавать).
        // Пока читали, трек мог смениться, поэтому применяем только к тому же id.
        if (mediaId != null) viewModelScope.launch {
            val disliked = runCatching { repo.isDisliked(mediaId) }.getOrDefault(false)
            if (player.state.value.currentTrack?.song?.id == mediaId) {
                _state.value = _state.value.copy(disliked = disliked)
            }
        }
        if (mediaId != lyricsForSongId) {
            _state.value = _state.value.copy(lyrics = null, lyricsLoading = false)
            lyricsForSongId = null
        }
    }

    fun toggleStar(song: Song) {
        val newValue = !_state.value.starred
        _state.value = _state.value.copy(starred = newValue)
        viewModelScope.launch {
            val ok = runCatching { repo.setStarred(newValue, songId = song.id) }.isSuccess
            if (ok) likeDownloads.onChanged(song, newValue)
            if (!ok) _state.value = _state.value.copy(starred = !newValue)
        }
    }

    /**
     * Запрет ставится локально сразу; сеть догоняет, офлайн-нажатие не теряется.
     * Дизлайк автоматически запускает следующий трек во всех клиентах;
     * снятие запрета (повторное нажатие) трек не пропускает.
     */
    fun toggleDislike(song: Song) {
        val newValue = !_state.value.disliked
        _state.value = _state.value.copy(disliked = newValue)
        viewModelScope.launch { repo.setDisliked(song.id, newValue) }
        if (com.ozgen.navicloud.playback.shouldSkipAfterDislike(newValue)) {
            player.excludeSong(song.id)
        }
    }

    fun loadLyrics(song: Song) {
        if (lyricsForSongId == song.id) return
        val requestedId = song.id
        lyricsForSongId = requestedId
        _state.value = _state.value.copy(lyrics = null, lyricsLoading = true)
        viewModelScope.launch {
            val lyrics = runCatching {
                repo.lyrics(song.id, song.artist, song.title, song.album, song.duration)
            }.getOrNull()
            // Пока шёл запрос, трек могли свайпнуть: текст старой песни не
            // должен лечь поверх новой.
            if (lyricsForSongId == requestedId) {
                if (lyrics == null) lyricsForSongId = null
                _state.value = _state.value.copy(lyrics = lyrics, lyricsLoading = false)
            }
        }
    }
}
