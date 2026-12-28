package com.ozgen.navicloud.playback

import com.ozgen.navicloud.core.model.Server
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.core.network.SubsonicClient
import com.ozgen.navicloud.data.ActiveDownload
import com.ozgen.navicloud.data.ApiCacheStore
import com.ozgen.navicloud.data.CachedEntry
import com.ozgen.navicloud.data.DownloadsPort
import com.ozgen.navicloud.data.LyricsSettings
import com.ozgen.navicloud.data.MusicRepository
import com.ozgen.navicloud.data.OfflineModeSource
import com.ozgen.navicloud.data.ServerSource
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

/**
 * «Любимое»: endless-дозаправка продолжает и зацикливает только избранное,
 * а не уходит в случайный каталог.
 */
class FavoritesContinuationTest {

    private fun song(id: String) = Song(
        id = id, title = id, album = null, albumId = null, artist = null, artistId = null,
        coverArt = null, duration = 180, track = null, discNumber = null, year = null,
        bitRate = null, suffix = null, contentType = null, size = null, starred = true,
    )

    @Test
    fun `fresh favorites not already in queue come first in order`() {
        val favs = listOf("tr_1", "tr_2", "tr_3", "tr_4").map(::song)
        val out = favoritesContinuation(favs, listOf("tr_1", "tr_2"), chunk = 10)
        assertEquals(listOf("tr_3", "tr_4"), out.map { it.id })
    }

    @Test
    fun `when all favorites are already queued the list starts over`() {
        val favs = listOf("tr_1", "tr_2", "tr_3").map(::song)
        val out = favoritesContinuation(favs, listOf("tr_1", "tr_2", "tr_3"), chunk = 2)
        assertEquals(listOf("tr_1", "tr_2"), out.map { it.id })
    }

    @Test
    fun `chunk cap, duplicates and empty library are respected`() {
        val favs = listOf("tr_1", "tr_1", "tr_2", "tr_3").map(::song)
        assertEquals(listOf("tr_1", "tr_2"), favoritesContinuation(favs, emptyList(), 2).map { it.id })
        assertEquals(emptyList(), favoritesContinuation(emptyList(), emptyList(), 5))
        assertEquals(emptyList(), favoritesContinuation(favs, emptyList(), 0))
    }

    @Test
    fun `queue core serves favorites from starred and never calls random songs`() = runBlocking {
        val harness = Harness(starredResponse = starred(listOf("tr_1", "tr_2", "tr_3")), offline = false)
        val first = harness.queue.fetchContinuation(PlaybackContext.Favorites, 10, listOf("tr_1"))
        assertEquals(listOf("tr_2", "tr_3"), first.map { it.id })
        assertTrue(harness.requests.all { it.url.encodedPath == "/rest/getStarred2" })

        val loop = harness.queue.fetchContinuation(
            PlaybackContext.Favorites, 2, listOf("tr_1", "tr_2", "tr_3"),
        )
        assertEquals(listOf("tr_1", "tr_2"), loop.map { it.id })
        assertTrue(harness.requests.none { it.url.encodedPath == "/rest/getRandomSongs" })
    }

    @Test
    fun `wave continuation keeps genre and subgenre in the next chunk request`() = runBlocking {
        val response =
            """{"subsonic-response":{"status":"ok","wave":{"song":[{"id":"tr_9","title":"Nine"}],""" +
                """"seed":{"mode":"subgenre","tags":["Deep House"]}}}}"""
        val harness = Harness(starredResponse = response, offline = false)
        val out = harness.queue.fetchContinuation(
            PlaybackContext.Wave(subgenre = "Deep House"), 50, listOf("tr_1"),
        )
        assertEquals(listOf("tr_9"), out.map { it.id })
        val request = harness.requests.single()
        assertEquals("/rest/wave", request.url.encodedPath)
        assertEquals("Deep House", request.url.queryParameter("subgenre"))
        assertNull(request.url.queryParameter("genre"))
        assertEquals("tr_1", request.url.queryParameter("exclude"))
    }

    @Test
    fun `all songs continuation stays inside liked songs and never asks random catalog`() = runBlocking {
        val harness = Harness(starredResponse = starred(listOf("tr_1", "tr_2", "tr_3")), offline = false)
        val out = harness.queue.fetchContinuation(PlaybackContext.AllSongs, 10, listOf("tr_1"))
        assertEquals(listOf("tr_2", "tr_3"), out.map { it.id })
        assertTrue(harness.requests.isNotEmpty())
        assertTrue(harness.requests.all { it.url.encodedPath == "/rest/getStarred2" })
        assertTrue(harness.requests.none { it.url.encodedPath == "/rest/getRandomSongs" })
    }

    @Test
    fun `empty favorites continue with nothing`() = runBlocking {
        val harness = Harness(starredResponse = starred(emptyList()), offline = false)
        val out = harness.queue.fetchContinuation(PlaybackContext.Favorites, 10, emptyList())
        assertTrue(out.isEmpty())
    }

    @Test
    fun `offline favorites never touch the network`() = runBlocking {
        val harness = Harness(starredResponse = starred(listOf("tr_1")), offline = true)
        val out = harness.queue.fetchContinuation(PlaybackContext.Favorites, 10, emptyList())
        assertTrue(out.isEmpty())
        assertTrue(harness.requests.isEmpty())
    }

    private fun starred(ids: List<String>): String {
        val songs = ids.joinToString(",") { """{"id":"$it","title":"Song $it","starred":"2026-12-19T00:00:00Z"}""" }
        return """{"subsonic-response":{"status":"ok","starred2":{"song":[$songs]}}}"""
    }

    private inner class Harness(starredResponse: String, offline: Boolean) {
        val requests = mutableListOf<Request>()
        val queue: QueueCore
        private val json = Json {
            ignoreUnknownKeys = true
            coerceInputValues = true
            explicitNulls = false
        }

        init {
            val server = Server(1, "test", "http://localhost", "user", "pass")
            val client = OkHttpClient.Builder()
                .addInterceptor { chain ->
                    val request = chain.request()
                    requests += request
                    Response.Builder()
                        .request(request)
                        .protocol(Protocol.HTTP_1_1)
                        .code(200)
                        .message("OK")
                        .body(starredResponse.toResponseBody("application/json".toMediaType()))
                        .build()
                }
                .build()
            val subsonic = SubsonicClient(server, client, json)
            val servers = object : ServerSource {
                override val servers: Flow<List<Server>> = flowOf(listOf(server))
                override val activeServer: Flow<Server?> = flowOf(server)
                override suspend fun activeClient(): SubsonicClient = subsonic
                override fun clientFor(server: Server): SubsonicClient = subsonic
                override suspend fun addServer(name: String, baseUrl: String, username: String, password: String) = 1L
                override suspend fun setActive(id: Long) = Unit
                override suspend fun removeServer(id: Long) = Unit
            }
            val offlineSource = object : OfflineModeSource {
                override val offlineMode: Flow<Boolean> = flowOf(offline)
            }
            val lyrics = object : LyricsSettings {
                override val internetLyricsEnabled: Flow<Boolean> = flowOf(false)
            }
            val cache = object : ApiCacheStore {
                private val entries = mutableMapOf<String, CachedEntry>()
                override suspend fun get(key: String): CachedEntry? = entries[key]
                override suspend fun put(entry: CachedEntry) { entries[entry.key] = entry }
                override suspend fun deleteByPrefix(prefix: String) {
                    entries.keys.filter { it.startsWith(prefix) }.forEach { entries.remove(it) }
                }
                override suspend fun clear() { entries.clear() }
                override suspend fun sizeBytes(): Long = 0L
            }
            val repo = MusicRepository(
                servers = servers,
                cache = cache,
                json = json,
                offline = offlineSource,
                okHttp = client,
                lyricsSettings = lyrics,
            )
            val store = object : QueueStateStore {
                override suspend fun save(json: String) = Unit
                override suspend fun load(): String? = null
                override suspend fun clear() = Unit
            }
            queue = QueueCore(
                music = repo,
                downloads = FakeDownloads(),
                offline = offlineSource,
                store = store,
                json = json,
            )
        }
    }

    private class FakeDownloads : DownloadsPort {
        override val downloadedIds: Flow<List<String>> = flowOf(emptyList())
        override val active: StateFlow<ActiveDownload?> = MutableStateFlow(null)
        override val totalSizeBytes: Flow<Long> = flowOf(0L)
        override val totalCount: Flow<Int> = flowOf(0)
        override fun downloadsFor(serverId: Long): Flow<List<Song>> = flowOf(emptyList())
        override suspend fun allDownloadedSongs(): List<Song> = emptyList()
        override fun enqueue(songs: List<Song>) = Unit
        override suspend fun delete(songId: String) = Unit
        override fun cancel(songId: String) = Unit
        override suspend fun clearAll() = Unit
        override suspend fun wipeAll() = Unit
    }
}
