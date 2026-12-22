package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.Server
import com.ozgen.navicloud.core.network.SubsonicClient
import com.ozgen.navicloud.playback.withProxyStreamFlag
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue

class PodcastDataTest {
    private val json = Json {
        ignoreUnknownKeys = true
        coerceInputValues = true
        explicitNulls = false
    }

    private fun clientWith(handler: (Request) -> String): Pair<SubsonicClient, MutableList<Request>> {
        val requests = mutableListOf<Request>()
        val server = Server(1, "test", "http://localhost", "user", "pass")
        val okHttp = OkHttpClient.Builder()
            .addInterceptor { chain ->
                val request = chain.request()
                requests += request
                Response.Builder()
                    .request(request)
                    .protocol(Protocol.HTTP_1_1)
                    .code(200)
                    .message("OK")
                    .body(handler(request).toResponseBody("application/json".toMediaType()))
                    .build()
            }
            .build()
        return SubsonicClient(server, okHttp, json) to requests
    }

    private fun repo(subsonic: SubsonicClient): MusicRepository {
        val server = subsonic.server
        val servers = object : ServerSource {
            override val servers: Flow<List<Server>> = flowOf(listOf(server))
            override val activeServer: Flow<Server?> = flowOf(server)
            override suspend fun activeClient(): SubsonicClient = subsonic
            override fun clientFor(server: Server): SubsonicClient = subsonic
            override suspend fun addServer(name: String, baseUrl: String, username: String, password: String) = 1L
            override suspend fun setActive(id: Long) = Unit
            override suspend fun removeServer(id: Long) = Unit
        }
        val offline = object : OfflineModeSource {
            override val offlineMode: Flow<Boolean> = flowOf(false)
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
        return MusicRepository(
            servers = servers,
            cache = cache,
            json = json,
            offline = offline,
            okHttp = OkHttpClient(),
            lyricsSettings = lyrics,
        )
    }

    @Test
    fun `podcast urls use api path and auth query`() {
        val (subsonic, _) = clientWith { "" }
        val stream = subsonic.podcastStreamUrl("pe_1")
        assertTrue(stream.contains("/api/podcasts/episodes/pe_1/stream"))
        assertTrue(stream.contains("fallback=1"))
        assertTrue(stream.contains("u=user"))
        assertTrue(stream.contains("t="))
        assertTrue(withProxyStreamFlag(stream).contains("proxy=1"))

        val cover = subsonic.podcastCoverUrl("pd_1")
        assertTrue(cover.contains("/api/podcasts/pd_1/cover"))
        assertTrue(cover.contains("u=user"))
    }

    @Test
    fun `repository maps home show and episode fields`() = runTest {
        val (subsonic, requests) = clientWith { req ->
            when {
                req.url.encodedPath.endsWith("/api/podcasts/home") ->
                    """{"status":"ok","shelves":[{"key":"top_ru","title":"Топ России","shows":[{"id":"pd_1","title":"Шоу","author":"Автор","cover_url":"https://img/1.jpg","genres":["История"]}]}]}"""
                req.url.encodedPath.endsWith("/api/podcasts/pd_1") ->
                    """{"status":"ok","show":{"id":"pd_1","title":"Шоу","author":"Автор","is_favorite":true},"episodes":[{"id":"pe_1","show_id":"pd_1","title":"Выпуск","duration":120,"duration_ms":120000,"position_ms":60000,"played":false,"in_progress":true,"published_at":"2026-12-22T10:00:00Z","show_title":"Шоу"}],"refresh_error":null}"""
                else -> """{"status":"failed","error":"нет"}"""
            }
        }
        val repo = repo(subsonic)
        val home = repo.podcastsHome()
        assertEquals("top_ru", home.shelves.single().key)
        assertEquals("pd_1", home.shelves.single().shows.single().id)
        assertEquals("Автор", home.shelves.single().shows.single().author)

        val detail = repo.podcastShow("pd_1")
        assertTrue(detail.show.isFavorite)
        val episode = detail.episodes.single()
        assertEquals("pe_1", episode.id)
        assertEquals(120000L, episode.durationMs)
        assertEquals(60000L, episode.positionMs)
        assertTrue(episode.inProgress)
        assertEquals("Шоу", episode.showTitle)
        assertTrue(requests.any { it.url.encodedPath.endsWith("/api/podcasts/pd_1") })
    }

    @Test
    fun `repository throws on failed response`() = runTest {
        val (subsonic, _) = clientWith { """{"status":"failed","error":"не русскоязычный подкаст"}""" }
        val repo = repo(subsonic)
        val error = assertFailsWith<IllegalStateException> { repo.podcastShow("pd_1") }
        assertEquals("не русскоязычный подкаст", error.message)
    }

    @Test
    fun `favorite mutation sends body and returns state`() = runTest {
        val (subsonic, requests) = clientWith { req ->
            if (req.url.encodedPath.endsWith("/favorite")) {
                """{"status":"ok","show_id":"pd_1","favorite":true}"""
            } else {
                """{"status":"ok","shelves":[]}"""
            }
        }
        val repo = repo(subsonic)
        assertTrue(repo.setPodcastFavorite("pd_1", true))
        val favorite = requests.last()
        assertTrue(favorite.url.encodedPath.endsWith("/api/podcasts/pd_1/favorite"))
        assertEquals("POST", favorite.method)
        val buffer = Buffer()
        favorite.body?.writeTo(buffer)
        assertEquals("""{"favorite":true}""", buffer.readUtf8())
    }
}
