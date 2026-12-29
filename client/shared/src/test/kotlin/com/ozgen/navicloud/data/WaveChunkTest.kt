package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.Server
import com.ozgen.navicloud.core.network.SubsonicClient
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.launch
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
 * Контракт API волны на клиенте: кусок по 50, `seed_track`, `exclude` и
 * свежая загрузка сразу в сеть, мимо дневного кэша `foryou:wave`.
 */
class WaveChunkTest {

    private val json = Json {
        ignoreUnknownKeys = true
        coerceInputValues = true
        explicitNulls = false
    }

    @Test
    fun `visible warm skips invalid and duplicate ids and stops at three tracks`() = runBlocking {
        val h = Harness(listOf(okWave("tr_1"), okWave()))
        val song = h.repo.waveChunk().songs.single()
        h.repo.warmVisible(listOf("", "pe_1", " ").map { song.copy(id = it) })
        h.repo.warmVisible(listOf("a", "a", "", "pe_2", "b", "c", "d").map { song.copy(id = it) })
        assertEquals(2, h.requests.size)
        val url = h.requests.last().url
        assertEquals("/rest/warm", url.encodedPath)
        assertEquals("a,b,c", url.queryParameter("ids"))
        assertNull(url.queryParameter("priority"))
    }

    @Test
    fun `chunk sends count 50 seed_track and exclude without touching daily cache`() = runBlocking {
        val h = Harness(listOf(okWave("tr_1", "tr_2"), okWave("tr_3")))
        val wave = h.repo.waveChunk(
            seedTrackId = "tr_777",
            excludeIds = listOf("tr_1", "tr_2", " ", "tr_1"),
        )

        assertEquals(listOf("tr_1", "tr_2"), wave.songs.map { it.id })
        val request = h.requests.single()
        assertEquals("/rest/wave", request.url.encodedPath)
        assertEquals("50", request.url.queryParameter("count"))
        assertEquals("tr_777", request.url.queryParameter("seed_track"))
        assertNull(request.url.queryParameter("seed"))
        assertEquals("tr_1,tr_2", request.url.queryParameter("exclude"))
        assertTrue(h.cache.gets.none { it.contains("foryou:wave") }, "кэш волны не читается")
        assertTrue(h.cache.puts.none { it.contains("foryou:wave") }, "кэш волны не пишется")
    }

    @Test
    fun `chunk always fetches fresh and does not overwrite daily cache`() = runBlocking {
        val h = Harness(listOf(okWave("tr_1"), okWave("tr_2")))
        val first = h.repo.wave(force = true)
        assertEquals(listOf("tr_1"), first.songs.map { it.id })
        assertEquals("50", h.requests[0].url.queryParameter("count"))
        assertEquals(1, h.cache.puts.count { it.contains("foryou:wave") })

        val chunk = h.repo.waveChunk()
        assertEquals(listOf("tr_2"), chunk.songs.map { it.id })
        assertEquals(2, h.requests.size)
        assertEquals(1, h.cache.puts.count { it.contains("foryou:wave") })
        assertEquals(1, h.cache.gets.count { it.contains("foryou:wave") })
        assertNull(h.requests[1].url.queryParameter("seed_track"))
        assertNull(h.requests[1].url.queryParameter("exclude"))
    }

    @Test
    fun `explicit seed_artist still bypasses daily cache and sends seed`() = runBlocking {
        val h = Harness(listOf(okWave("tr_9")))
        val wave = h.repo.wave(count = 30, seedArtistId = "ar_99")

        assertEquals(listOf("tr_9"), wave.songs.map { it.id })
        val request = h.requests.single()
        assertEquals("30", request.url.queryParameter("count"))
        assertEquals("ar_99", request.url.queryParameter("seed"))
        assertNull(request.url.queryParameter("seed_track"))
        assertTrue(h.cache.puts.none { it.contains("foryou:wave") })
    }

    @Test
    fun `station chunk sends station param and bypasses daily cache`() = runBlocking {
        val h = Harness(listOf(okWave("tr_10", "tr_11")))
        val wave = h.repo.waveChunk(station = "work", excludeIds = listOf("tr_10"))

        assertEquals(listOf("tr_10", "tr_11"), wave.songs.map { it.id })
        val request = h.requests.single()
        assertEquals("work", request.url.queryParameter("station"))
        assertNull(request.url.queryParameter("seed_track"))
        assertEquals("tr_10", request.url.queryParameter("exclude"))
        assertTrue(h.cache.puts.none { it.contains("foryou:wave") })
    }

    @Test
    fun `genre and subgenre params are sent and bypass daily cache`() = runBlocking {
        val h = Harness(listOf(okWave("tr_12")))
        val wave = h.repo.wave(
            count = 12,
            genre = "Electronic",
            subgenre = "Deep House",
        )

        assertEquals(listOf("tr_12"), wave.songs.map { it.id })
        val request = h.requests.single()
        assertEquals("12", request.url.queryParameter("count"))
        assertEquals("Electronic", request.url.queryParameter("genre"))
        assertEquals("Deep House", request.url.queryParameter("subgenre"))
        assertTrue(h.cache.puts.none { it.contains("foryou:wave") })
        assertTrue(h.cache.gets.none { it.contains("foryou:wave") })
    }

    @Test
    fun `chunk sends genre and subgenre with exclude`() = runBlocking {
        val h = Harness(listOf(okWave("tr_13")))
        val wave = h.repo.waveChunk(
            seedTrackId = null,
            genre = "Electronic",
            subgenre = "Deep House",
            excludeIds = listOf("tr_1"),
        )

        assertEquals(listOf("tr_13"), wave.songs.map { it.id })
        val request = h.requests.single()
        assertEquals("Electronic", request.url.queryParameter("genre"))
        assertEquals("Deep House", request.url.queryParameter("subgenre"))
        assertEquals("tr_1", request.url.queryParameter("exclude"))
    }

    @Test
    fun `track_genres setting travels with wave and chunk requests`() = runBlocking {
        val off = Harness(listOf(okWave("tr_1"), okWave("tr_2")), trackGenres = false)
        off.repo.waveChunk(subgenre = "Deep House")
        assertEquals("0", off.requests.single().url.queryParameter("track_genres"))

        val on = Harness(listOf(okWave("tr_1"), okWave("tr_2")), trackGenres = true)
        on.repo.wave(force = true)
        on.repo.waveChunk()
        assertTrue(on.requests.all { it.url.queryParameter("track_genres") == "1" })
    }

    @Test
    fun `failed server degrades to empty wave instead of throwing`() = runBlocking {
        val h = Harness(
            listOf(
                """{"subsonic-response":{"status":"failed","error":{"code":0,"message":"Deezer unavailable"}}}""",
            ),
        )
        val wave = h.repo.waveChunk(seedTrackId = "tr_777")
        assertTrue(wave.songs.isEmpty())
        assertNull(wave.seed)
    }

    @Test
    fun `formatWaveExclude strips blanks dedupes and keeps the tail`() {
        assertNull(formatWaveExclude(emptyList()))
        assertNull(formatWaveExclude(listOf("", "  ")))
        assertEquals("tr_1,tr_2", formatWaveExclude(listOf("tr_1", " ", "tr_2", "tr_1")))
        assertEquals("3,4", formatWaveExclude(listOf("1", "2", "3", "4"), limit = 2))
    }

    private fun okWave(vararg ids: String): String {
        val songs = ids.joinToString(",") { """{"id":"$it","title":"Song $it"}""" }
        return """{"subsonic-response":{"status":"ok","wave":{"song":[$songs],""" +
            """"seed":{"mode":"history","artists":[],"chart_used":false,"tags":["Rock & Alternative"]}}}}"""
    }

    @Test
    fun `fast head plays while full recommendations are in flight and is never duplicated`() = runBlocking {
        val gate = java.util.concurrent.CountDownLatch(1)
        val ready = kotlinx.coroutines.CompletableDeferred<String>()
        val h = Harness(emptyList()) { request ->
            when (request.url.encodedPath) {
                "/rest/waveStart" -> okWave("tr_1", "tr_2")
                "/rest/wave" -> {
                    gate.await(4, java.util.concurrent.TimeUnit.SECONDS)
                    okWave("tr_2", "tr_3", "tr_4")
                }
                else -> okWave()
            }
        }
        val preparation = launch { h.repo.prepareWave { ready.complete(it.id) } }
        try {
            assertEquals("tr_1", kotlinx.coroutines.withTimeout(2500) { ready.await() })
            val first = h.repo.firstWave().songs.map { it.id }
            assertEquals(listOf("tr_1", "tr_2"), first)
            gate.countDown()
            val more = h.repo.waveChunk(excludeIds = first)
            assertEquals(listOf("tr_3", "tr_4"), more.songs.map { it.id })
            preparation.join()
            assertEquals(1, h.requests.count { it.url.encodedPath == "/rest/wave" })
        } finally {
            gate.countDown()
        }
    }

    @Test
    fun `first wave starts its own fast head even without prepare`() = runBlocking {
        val gate = java.util.concurrent.CountDownLatch(1)
        val h = Harness(emptyList()) { request ->
            when (request.url.encodedPath) {
                "/rest/waveStart" -> okWave("tr_1")
                "/rest/wave" -> {
                    gate.await(4, java.util.concurrent.TimeUnit.SECONDS)
                    okWave("tr_1", "tr_2", "tr_3")
                }
                else -> okWave()
            }
        }
        try {
            val first = h.repo.firstWave()
            assertEquals(listOf("tr_1"), first.songs.map { it.id })
            gate.countDown()
            val tail = h.repo.waveChunk(excludeIds = first.songs.map { it.id })
            assertEquals(listOf("tr_2", "tr_3"), tail.songs.map { it.id })
            assertEquals(1, h.requests.count { it.url.encodedPath == "/rest/wave" })
        } finally {
            gate.countDown()
        }
    }

    @Test
    fun `failed full wave does not cancel the prepared fast head`() = runBlocking {
        val ready = kotlinx.coroutines.CompletableDeferred<String>()
        val h = Harness(emptyList()) { request ->
            when (request.url.encodedPath) {
                "/rest/waveStart" -> okWave("tr_1", "tr_2")
                "/rest/wave" -> """{"subsonic-response":{"status":"failed","error":{"code":0,"message":"boom"}}}"""
                else -> okWave()
            }
        }
        launch { h.repo.prepareWave { ready.complete(it.id) } }
        assertEquals("tr_1", kotlinx.coroutines.withTimeout(2500) { ready.await() })
        val first = h.repo.firstWave()
        assertEquals(listOf("tr_1", "tr_2"), first.songs.map { it.id })
        assertEquals(1, h.requests.count { it.url.encodedPath == "/rest/wave" })
        assertEquals(1, h.requests.count { it.url.encodedPath == "/rest/waveStart" })
    }

    @Test
    fun `next warm is bounded and skips duplicate blank and podcast ids`() = runBlocking {
        val h = Harness(listOf(okWave()))
        h.repo.warm(listOf("a", "", "a", "pe_1", "b", "c", "d"), upcoming = true)
        val url = h.requests.single().url
        assertEquals("a,b,c", url.queryParameter("ids"))
        assertEquals("next", url.queryParameter("priority"))
    }

    private inner class Harness(
        responses: List<String>,
        private val trackGenres: Boolean = true,
        private val response: ((Request) -> String)? = null,
    ) {
        val requests = java.util.concurrent.CopyOnWriteArrayList<Request>()
        val cache = FakeCache()
        private val queue = ArrayDeque(responses)
        val repo: MusicRepository

        init {
            val server = Server(1, "test", "http://localhost", "user", "pass")
            val client = OkHttpClient.Builder()
                .addInterceptor { chain ->
                    val request = chain.request()
                    requests += request
                    val body = response?.invoke(request) ?: queue.removeFirstOrNull()
                        ?: error("unexpected request: ${request.url}")
                    Response.Builder()
                        .request(request)
                        .protocol(Protocol.HTTP_1_1)
                        .code(200)
                        .message("OK")
                        .body(body.toResponseBody("application/json".toMediaType()))
                        .build()
                }
                .build()
            val subsonic = SubsonicClient(server, client, json)
            val servers = object : ServerSource {
                override val servers: Flow<List<Server>> = flowOf(listOf(server))
                override val activeServer: Flow<Server?> = flowOf(server)
                override suspend fun activeClient(): SubsonicClient = subsonic
                override fun clientFor(server: Server): SubsonicClient = subsonic
                override suspend fun addServer(
                    name: String,
                    baseUrl: String,
                    username: String,
                    password: String,
                ): Long = 1L

                override suspend fun setActive(id: Long) = Unit
                override suspend fun removeServer(id: Long) = Unit
            }
            val offline = object : OfflineModeSource {
                override val offlineMode: Flow<Boolean> = flowOf(false)
            }
            val lyrics = object : LyricsSettings {
                override val internetLyricsEnabled: Flow<Boolean> = flowOf(false)
            }
            val waveGenres = object : WaveGenresSettings {
                override val trackGenresEnabled: Flow<Boolean> = flowOf(trackGenres)
            }
            repo = MusicRepository(
                servers = servers,
                cache = cache,
                json = json,
                offline = offline,
                okHttp = client,
                lyricsSettings = lyrics,
                waveGenresSettings = waveGenres,
            )
        }
    }

    private class FakeCache : ApiCacheStore {
        val entries = mutableMapOf<String, CachedEntry>()
        val gets = mutableListOf<String>()
        val puts = mutableListOf<String>()

        override suspend fun get(key: String): CachedEntry? {
            gets += key
            return entries[key]
        }

        override suspend fun put(entry: CachedEntry) {
            puts += entry.key
            entries[entry.key] = entry
        }

        override suspend fun deleteByPrefix(prefix: String) {
            entries.keys.filter { it.startsWith(prefix) }.forEach { entries.remove(it) }
        }

        override suspend fun clear() {
            entries.clear()
        }

        override suspend fun sizeBytes(): Long = 0L
    }
}
