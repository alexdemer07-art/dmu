package com.ozgen.navicloud.playback

import com.ozgen.navicloud.core.model.Server
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.core.network.SubsonicClient
import com.ozgen.navicloud.data.ActiveDownload
import com.ozgen.navicloud.data.ApiCacheStore
import com.ozgen.navicloud.data.CachedEntry
import com.ozgen.navicloud.data.DislikeState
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
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import okhttp3.OkHttpClient
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class QueueRestoreTest {

    private val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false }

    @Test
    fun `restore drops disliked songs and keeps position of surviving current`() = runBlocking {
        val harness = Harness(disliked = listOf("tr_2"))
        harness.store.json = persisted(listOf("tr_1", "tr_2", "tr_3"), index = 1, positionMs = 12_345L)

        val restored = harness.queue.restore()

        assertNotNull(restored)
        assertEquals(listOf("tr_1", "tr_3"), restored.songs.map { it.id })
        assertEquals(1, restored.index)
        assertEquals(0L, restored.positionMs)
        assertEquals("wave", restored.contextLabel)
        assertTrue(!harness.store.cleared)
    }

    @Test
    fun `restore shifts index when disliked song is before current`() = runBlocking {
        val harness = Harness(disliked = listOf("tr_1"))
        harness.store.json = persisted(listOf("tr_1", "tr_2", "tr_3"), index = 2, positionMs = 5_000L)

        val restored = harness.queue.restore()

        assertNotNull(restored)
        assertEquals(listOf("tr_2", "tr_3"), restored.songs.map { it.id })
        assertEquals(1, restored.index)
        assertEquals(5_000L, restored.positionMs)
    }

    @Test
    fun `restore clears storage when every song is disliked`() = runBlocking {
        val harness = Harness(disliked = listOf("tr_1", "tr_2"))
        harness.store.json = persisted(listOf("tr_1", "tr_2"), index = 0, positionMs = 100L)

        assertNull(harness.queue.restore())
        assertTrue(harness.store.cleared)
    }

    @Test
    fun `restore keeps playback context endless and shuffle flags`() = runBlocking {
        val harness = Harness(disliked = emptyList())
        harness.store.json = persisted(
            listOf("tr_1", "tr_2"),
            index = 1,
            positionMs = 7_000L,
            context = PlaybackContext.Favorites,
            endless = true,
            shuffle = true,
        )

        val restored = harness.queue.restore()

        assertNotNull(restored)
        assertEquals(PlaybackContext.Favorites, restored.context)
        assertTrue(restored.endless)
        assertTrue(restored.shuffle)
    }

    @Test
    fun `old persisted queue without new fields restores defaults safely`() = runBlocking {
        val harness = Harness(disliked = emptyList())
        harness.store.json =
            """{"tracks":[{"id":"tr_1","title":"Song tr_1","duration":180}],""" +
                """"index":0,"positionMs":100,"contextLabel":"favorites"}"""

        val restored = harness.queue.restore()

        assertNotNull(restored)
        assertNull(restored.context)
        assertTrue(!restored.endless)
        assertTrue(!restored.shuffle)
    }

    private fun persisted(
        ids: List<String>,
        index: Int,
        positionMs: Long,
        context: PlaybackContext? = null,
        endless: Boolean = false,
        shuffle: Boolean = false,
    ): String =
        json.encodeToString(
            PersistedQueueState(
                tracks = ids.map { PersistedTrack(id = it, title = "Song $it", duration = 180) },
                index = index,
                positionMs = positionMs,
                contextLabel = "wave",
                context = context,
                endless = endless,
                shuffle = shuffle,
            ),
        )

    private inner class Harness(disliked: List<String>) {
        val store = FakeStore()
        val queue: QueueCore

        init {
            val server = Server(1, "test", "http://localhost", "user", "pass")
            val client = OkHttpClient()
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
            val offline = object : OfflineModeSource {
                override val offlineMode: Flow<Boolean> = flowOf(false)
            }
            val lyrics = object : LyricsSettings {
                override val internetLyricsEnabled: Flow<Boolean> = flowOf(false)
            }
            val cache = FakeCache()
            cache.seed(
                "1:c4:dislikes",
                json.encodeToString(DislikeState(ids = disliked)),
            )
            val repo = MusicRepository(
                servers = servers,
                cache = cache,
                json = json,
                offline = offline,
                okHttp = client,
                lyricsSettings = lyrics,
            )
            queue = QueueCore(
                music = repo,
                downloads = FakeDownloads(),
                offline = offline,
                store = store,
                json = json,
            )
        }
    }

    private class FakeStore : QueueStateStore {
        var json: String? = null
        var cleared = false
        override suspend fun save(json: String) { this.json = json }
        override suspend fun load(): String? = json
        override suspend fun clear() { cleared = true; json = null }
    }

    private class FakeCache : ApiCacheStore {
        private val entries = mutableMapOf<String, CachedEntry>()
        fun seed(key: String, json: String) {
            entries[key] = CachedEntry(key = key, json = json, updatedAt = System.currentTimeMillis())
        }
        override suspend fun get(key: String): CachedEntry? = entries[key]
        override suspend fun put(entry: CachedEntry) { entries[entry.key] = entry }
        override suspend fun deleteByPrefix(prefix: String) {
            entries.keys.filter { it.startsWith(prefix) }.forEach { entries.remove(it) }
        }
        override suspend fun clear() { entries.clear() }
        override suspend fun sizeBytes(): Long = 0L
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
