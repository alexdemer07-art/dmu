package com.ozgen.navicloud.playback

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

/**
 * Правила бесконечной волны и прогрева очереди: волна сама включает
 * автовоспроизведение, дозапрос идёт от текущего артиста, а греть надо
 * следующие за текущим треки, не больше лимита.
 */
class PlaybackRulesTest {

    @Test
    fun `proxy stream flag is appended once and only for real query param`() {
        val direct = "https://music.demerdxbx.ru/rest/stream?u=u&t=t&s=s&id=tr_1"
        val proxied = withProxyStreamFlag(direct)
        assertEquals("$direct&proxy=1", proxied)
        assertTrue(isProxiedStreamUrl(proxied))
        assertFalse(isProxiedStreamUrl(direct))
        assertEquals(proxied, withProxyStreamFlag(proxied))
        assertEquals(
            "https://music.demerdxbx.ru/rest/stream?proxy=1",
            withProxyStreamFlag("https://music.demerdxbx.ru/rest/stream"),
        )
        assertFalse(isProxiedStreamUrl("https://music.demerdxbx.ru/rest/stream?xproxy=1"))
    }

    @Test
    fun `wave turns autoplay on even when it was off`() {
        assertTrue(endlessAfterPlay(false, PlaybackContext.Wave("1")))
        assertTrue(endlessAfterPlay(false, PlaybackContext.Wave(null)))
        assertTrue(endlessAfterPlay(false, PlaybackContext.Wave(station = "work")))
    }

    @Test
    fun `other contexts keep autoplay setting as is`() {
        assertFalse(endlessAfterPlay(false, PlaybackContext.Album("a1", "ar1")))
        assertFalse(endlessAfterPlay(false, PlaybackContext.Playlist("p1")))
        assertFalse(endlessAfterPlay(false, PlaybackContext.Favorites))
        assertFalse(endlessAfterPlay(false, null))
        assertTrue(endlessAfterPlay(true, PlaybackContext.Album("a1", "ar1")))
    }

    @Test
    fun `wave continuation keeps the same context and never reseeds by playing artist`() {
        val personal = PlaybackContext.Wave()
        val artistRadio = PlaybackContext.Wave(seedArtistId = "ar_start")
        val byTrack = PlaybackContext.Wave(seedTrackId = "tr_7")
        assertEquals(personal, personal.continuationFor("ar_now"))
        assertEquals(artistRadio, artistRadio.continuationFor("ar_now"))
        assertEquals(byTrack, byTrack.continuationFor("ar_now"))
        assertEquals(artistRadio, artistRadio.continuationFor(null))
    }

    @Test
    fun `other contexts continue unchanged`() {
        val artist = PlaybackContext.Artist("ar1")
        val playlist = PlaybackContext.Playlist("p1")
        assertEquals(artist, artist.continuationFor("ar_now"))
        assertEquals(playlist, playlist.continuationFor("ar_now"))
        assertEquals(PlaybackContext.Favorites, PlaybackContext.Favorites.continuationFor("ar_now"))
        assertNull(null.continuationFor("ar_now"))
    }

    @Test
    fun `dislike advances to next track only when it is set, not when removed`() {
        assertTrue(shouldSkipAfterDislike(true))
        assertFalse(shouldSkipAfterDislike(false))
    }

    @Test
    fun `network playback error pauses instead of walking the queue`() {
        assertEquals(
            PlaybackErrorAction.RETRY_VIA_PROXY,
            playbackErrorAction(
                isNetworkError = true,
                canRetryProxy = true,
                consecutiveErrors = 0,
                queueSize = 5000,
            ),
        )
        assertEquals(
            PlaybackErrorAction.PAUSE,
            playbackErrorAction(
                isNetworkError = true,
                canRetryProxy = false,
                consecutiveErrors = 0,
                queueSize = 5000,
            ),
        )
    }

    @Test
    fun `broken source skips only a few times before pausing`() {
        assertEquals(
            PlaybackErrorAction.SKIP_NEXT,
            playbackErrorAction(
                isNetworkError = false,
                canRetryProxy = false,
                consecutiveErrors = MAX_CONSECUTIVE_PLAYBACK_ERRORS - 1,
                queueSize = 5000,
            ),
        )
        assertEquals(
            PlaybackErrorAction.PAUSE,
            playbackErrorAction(
                isNetworkError = false,
                canRetryProxy = false,
                consecutiveErrors = MAX_CONSECUTIVE_PLAYBACK_ERRORS,
                queueSize = 5000,
            ),
        )
        assertEquals(
            PlaybackErrorAction.PAUSE,
            playbackErrorAction(
                isNetworkError = false,
                canRetryProxy = false,
                consecutiveErrors = 0,
                queueSize = 1,
            ),
        )
    }

    @Test
    fun `wave tab opens full player and resumes paused wave`() {
        assertTrue(
            shouldExpandPlayerOnWaveEntry(PlaybackContext.Wave(), hasCurrentTrack = true),
        )
        assertFalse(
            shouldExpandPlayerOnWaveEntry(PlaybackContext.Album("a1", "ar1"), hasCurrentTrack = true),
        )
        assertFalse(
            shouldExpandPlayerOnWaveEntry(PlaybackContext.Wave(), hasCurrentTrack = false),
        )
        assertTrue(
            shouldResumePausedWaveOnEntry(
                PlaybackContext.Wave(), hasCurrentTrack = true, isPlaying = false, isBuffering = false,
            ),
        )
        assertFalse(
            shouldResumePausedWaveOnEntry(
                PlaybackContext.Wave(), hasCurrentTrack = true, isPlaying = true, isBuffering = false,
            ),
        )
        assertFalse(
            shouldResumePausedWaveOnEntry(
                PlaybackContext.Album("a1", "ar1"), hasCurrentTrack = true, isPlaying = false, isBuffering = false,
            ),
        )
    }

    @Test
    fun `station is endless but does not hijack the wave tab`() {
        val station = PlaybackContext.Wave(station = "work")
        assertFalse(shouldExpandPlayerOnWaveEntry(station, hasCurrentTrack = true))
        assertFalse(
            shouldResumePausedWaveOnEntry(
                station, hasCurrentTrack = true, isPlaying = false, isBuffering = false,
            ),
        )
        assertTrue(
            shouldAutoStartWave(
                loaded = true, hasSongs = true, autoStarted = false,
                currentContext = station, hasCurrentTrack = true,
            ),
        )
        assertEquals(station, station.continuationFor("ar_now"))
    }

    @Test
    fun `empty first wave fetch is retried exactly once`() {
        assertTrue(shouldRetryWaveFetch(songsEmpty = true, attempt = 0))
        assertFalse(shouldRetryWaveFetch(songsEmpty = false, attempt = 0))
        assertFalse(shouldRetryWaveFetch(songsEmpty = true, attempt = 1))
    }

    @Test
    fun `wave tab autostarts only after load, once, and never over a paused or playing wave`() {
        // Loaded, non-empty, untouched player -> start.
        assertTrue(
            shouldAutoStartWave(
                loaded = true, hasSongs = true, autoStarted = false,
                currentContext = null, hasCurrentTrack = false,
            ),
        )
        // Another context playing (album/playlist) -> tab means "turn the wave on".
        assertTrue(
            shouldAutoStartWave(
                loaded = true, hasSongs = true, autoStarted = false,
                currentContext = PlaybackContext.Album("a1", "ar1"), hasCurrentTrack = true,
            ),
        )
        // Already playing or manually paused wave -> leave the player alone.
        assertFalse(
            shouldAutoStartWave(
                loaded = true, hasSongs = true, autoStarted = false,
                currentContext = PlaybackContext.Wave(), hasCurrentTrack = true,
            ),
        )
        // Already tried / still loading / empty wave -> nothing.
        assertFalse(
            shouldAutoStartWave(
                loaded = true, hasSongs = true, autoStarted = true,
                currentContext = null, hasCurrentTrack = false,
            ),
        )
        assertFalse(
            shouldAutoStartWave(
                loaded = false, hasSongs = true, autoStarted = false,
                currentContext = null, hasCurrentTrack = false,
            ),
        )
        assertFalse(
            shouldAutoStartWave(
                loaded = true, hasSongs = false, autoStarted = false,
                currentContext = null, hasCurrentTrack = false,
            ),
        )
    }

    @Test
    fun `warm ahead skips current track and takes the next chunk`() {
        val ids = (1..10).map { "tr_$it" }
        assertEquals(
            listOf("tr_4", "tr_5", "tr_6"),
            warmAheadIds(ids, currentIndex = 2, ahead = 3),
        )
    }

    @Test
    fun `warm ahead near the end takes only what is left`() {
        assertEquals(
            listOf("tr_9", "tr_10"),
            warmAheadIds((1..10).map { "tr_$it" }, currentIndex = 7, ahead = 5),
        )
    }

    @Test
    fun `warm ahead returns nothing on the last track or empty queue`() {
        assertEquals(emptyList(), warmAheadIds(listOf("tr_1"), currentIndex = 0))
        assertEquals(emptyList(), warmAheadIds(emptyList(), currentIndex = 0))
        assertEquals(emptyList(), warmAheadIds(listOf("tr_1"), currentIndex = 0, ahead = 0))
    }

    @Test
    fun `warm ahead starts from the first track when index is unknown`() {
        assertEquals(
            listOf("tr_1", "tr_2", "tr_3"),
            warmAheadIds((1..5).map { "tr_$it" }, currentIndex = -1, ahead = 3),
        )
    }

    @Test
    fun `warm ahead skips blanks and duplicates`() {
        assertEquals(
            listOf("tr_2", "tr_3"),
            warmAheadIds(listOf("tr_1", "", "tr_2", "tr_2", "tr_3"), currentIndex = 0, ahead = 10),
        )
    }

    @Test
    fun `fallback stream endpoint matches music and podcast streams only`() {
        assertTrue(isFallbackStreamEndpoint("/rest/stream", "1"))
        assertTrue(isFallbackStreamEndpoint("/api/podcasts/episodes/pd_1/stream", "1"))
        assertFalse(isFallbackStreamEndpoint("/rest/stream", null))
        assertFalse(isFallbackStreamEndpoint("/api/podcasts/episodes/pd_1/stream", "0"))
        assertFalse(isFallbackStreamEndpoint("/api/stream/tr_1", "1"))
        assertFalse(isFallbackStreamEndpoint("/rest/download", "1"))
    }

    @Test
    fun `default warm ahead is three tracks`() {
        val ids = (1..30).map { "tr_$it" }
        assertEquals(
            (2..4).map { "tr_$it" },
            warmAheadIds(ids, currentIndex = 0),
        )
    }
}
