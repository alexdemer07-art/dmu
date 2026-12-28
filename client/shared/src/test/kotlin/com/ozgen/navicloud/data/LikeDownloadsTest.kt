package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.Song
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.runTest
import kotlin.test.Test
import kotlin.test.assertEquals

/**
 * Правило «лайк = скачивание» теперь условное: при выключенной галочке устройство
 * не трогаем вообще, при включённой — работает как раньше, а включение догоняет
 * все прошлые лайки. Тесты на фейковом порте, время виртуальное.
 */
class LikeDownloadsTest {

    @Test
    fun `выключено — лайк не ставит трек в очередь`() = runTest {
        val port = FakeDownloads()
        val coordinator = likeDownloads(port, enabled = MutableStateFlow(false))

        coordinator.onChanged(song("1"), true)
        delay(2_000)

        assertEquals(emptyList(), port.enqueued)
    }

    @Test
    fun `выключено — снятие лайка ничего не удаляет`() = runTest {
        val port = FakeDownloads()
        val coordinator = likeDownloads(port, enabled = MutableStateFlow(false))

        coordinator.onChanged(song("1"), false)
        delay(2_000)

        assertEquals(emptyList(), port.cancelledIds)
        assertEquals(emptyList(), port.deletedIds)
    }

    @Test
    fun `включено — лайк ставит трек в очередь после паузы`() = runTest {
        val port = FakeDownloads()
        val coordinator = likeDownloads(port, enabled = MutableStateFlow(true))

        coordinator.onChanged(song("1"), true)
        delay(2_000)

        assertEquals(listOf("1"), port.enqueued.map { it.id })
    }

    @Test
    fun `включено — снятие лайка обрывает и удаляет`() = runTest {
        val port = FakeDownloads()
        val coordinator = likeDownloads(port, enabled = MutableStateFlow(true))

        coordinator.onChanged(song("1"), false)
        delay(2_000)

        assertEquals(listOf("1"), port.cancelledIds)
        assertEquals(listOf("1"), port.deletedIds)
    }

    @Test
    fun `выключено — стартовая сверка ничего не докачивает`() = runTest {
        val port = FakeDownloads()
        val coordinator = likeDownloads(port, enabled = MutableStateFlow(false))

        coordinator.syncMissing(listOf(song("1"), song("2")), have = emptySet())
        delay(2_000)

        assertEquals(emptyList(), port.enqueued)
    }

    @Test
    fun `включено — стартовая сверка берёт только отсутствующие`() = runTest {
        val port = FakeDownloads()
        val coordinator = likeDownloads(port, enabled = MutableStateFlow(true))

        coordinator.syncMissing(listOf(song("1"), song("2")), have = setOf("2"))
        delay(2_000)

        assertEquals(listOf("1"), port.enqueued.map { it.id })
    }

    @Test
    fun `включение галочки докачивает все любимые, кроме скачанных`() = runTest {
        val port = FakeDownloads()
        port.markDownloaded("2")
        val enabled = MutableStateFlow(false)
        val coordinator = likeDownloads(port, enabled = enabled, starred = { listOf(song("1"), song("2"), song("3")) })

        enabled.value = true
        delay(2_000)

        assertEquals(listOf("1", "3"), port.enqueued.map { it.id }.sorted())
    }

    @Test
    fun `после стирания повторное включение снова ставит треки в очередь`() = runTest {
        val port = FakeDownloads()
        val enabled = MutableStateFlow(true)
        val coordinator = likeDownloads(port, enabled = enabled, starred = { listOf(song("1")) })

        coordinator.syncMissing(listOf(song("1")), have = emptySet())
        delay(2_000)
        assertEquals(listOf("1"), port.enqueued.map { it.id })

        coordinator.wipe()
        delay(2_000)
        assertEquals(1, port.wipeCount)
        assertEquals(emptyList(), port.downloadedIds.first())

        // Выключили и снова включили: трек обязан вернуться в очередь.
        enabled.value = false
        delay(2_000)
        enabled.value = true
        delay(2_000)

        assertEquals(listOf("1", "1"), port.enqueued.map { it.id })
    }

    private fun kotlinx.coroutines.test.TestScope.likeDownloads(
        port: FakeDownloads,
        enabled: StateFlow<Boolean>,
        starred: suspend () -> List<Song> = { emptyList() },
    ) = LikeDownloads(
        downloads = port,
        enabled = enabled,
        starred = starred,
        delayMs = 1_000,
        scope = backgroundScope,
    )

    private fun song(id: String) = Song(
        id = id,
        title = "Track $id",
        album = null,
        albumId = null,
        artist = null,
        artistId = null,
        coverArt = null,
        duration = 0,
        track = null,
        discNumber = null,
        year = null,
        bitRate = null,
        suffix = null,
        contentType = null,
        size = null,
        starred = false,
    )
}

/** Порт без файлов: запоминает, что у него просили, и ничего не качает. */
private class FakeDownloads : DownloadsPort {
    val enqueued = mutableListOf<Song>()
    val cancelledIds = mutableListOf<String>()
    val deletedIds = mutableListOf<String>()
    var wipeCount = 0

    private val ids = MutableStateFlow<List<String>>(emptyList())

    override val downloadedIds: Flow<List<String>> = ids
    override val active: StateFlow<ActiveDownload?> = MutableStateFlow(null)
    override val totalSizeBytes: Flow<Long> = MutableStateFlow(0L)
    override val totalCount: Flow<Int> = MutableStateFlow(0)

    fun markDownloaded(vararg songIds: String) {
        ids.value = ids.value + songIds
    }

    override fun downloadsFor(serverId: Long): Flow<List<Song>> = flowOf(emptyList())

    override suspend fun allDownloadedSongs(): List<Song> = emptyList()

    override fun enqueue(songs: List<Song>) {
        enqueued += songs
    }

    override suspend fun delete(songId: String) {
        deletedIds += songId
        ids.value = ids.value - songId
    }

    override fun cancel(songId: String) {
        cancelledIds += songId
    }

    override suspend fun clearAll() {
        ids.value = emptyList()
    }

    override suspend fun wipeAll() {
        wipeCount++
        ids.value = emptyList()
    }
}
