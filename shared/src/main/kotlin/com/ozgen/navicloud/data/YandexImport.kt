package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.network.dto.ImportCommitRequest
import com.ozgen.navicloud.core.network.dto.ImportTextRequest
import com.ozgen.navicloud.core.yandex.PlaylistFetch
import com.ozgen.navicloud.core.yandex.YandexPlaylist
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** Итог импорта: один тип на все исходы, чтобы экран не ловил исключения. */
sealed interface ImportOutcome {
    data class Done(
        val playlist: String?,
        /** Сколько строк прочитали в плейлисте (после отбраковки). */
        val lines: Int,
        /** Сколько из них нашлось в каталоге и ушло в библиотеку. */
        val resolved: Int,
        val added: Int,
        val queued: Int,
    ) : ImportOutcome

    data class Failed(val reason: Reason) : ImportOutcome

    enum class Reason {
        NOT_A_PLAYLIST,
        VPN,
        PRIVATE,
        EMPTY,
        UPSTREAM,
        NETWORK,
        SERVER,
    }
}

/** Этап импорта — экран по нему рисует подпись под кнопкой. */
enum class ImportStage { FETCHING, RESOLVING }

/**
 * Импорт плейлиста по ссылке целиком на клиенте.
 *
 * Ссылку и треки забирает устройство (у него российский IP, у VPS его нет),
 * серверу достаётся готовый список строк — он ищет их в каталоге и ставит
 * задания существующими `/api/import/…`.
 */
class YandexImport(private val servers: ServerSource) {

    suspend fun run(
        url: String,
        userAgent: String = "DMU",
        onStage: (ImportStage) -> Unit = {},
    ): ImportOutcome {
        val ref = YandexPlaylist.parseRef(url)
            ?: return ImportOutcome.Failed(ImportOutcome.Reason.NOT_A_PLAYLIST)

        val client = servers.activeClient()

        onStage(ImportStage.FETCHING)
        val tracked = when (val fetched = withContext(Dispatchers.IO) {
            YandexPlaylist.fetch(client.okHttp, ref, userAgent)
        }) {
            is PlaylistFetch.Failed -> return ImportOutcome.Failed(fetched.reason.asImportReason())
            is PlaylistFetch.Ok -> fetched.tracks
        }

        val lines = tracked.lines.take(LIMIT)
        if (lines.isEmpty()) return ImportOutcome.Failed(ImportOutcome.Reason.EMPTY)

        onStage(ImportStage.RESOLVING)
        val resolve = runCatching {
            client.dmu.importResolve(ImportTextRequest(text = lines.joinToString("\n"), limit = LIMIT))
        }.getOrNull() ?: return ImportOutcome.Failed(ImportOutcome.Reason.SERVER)
        if (!resolve.accepted) return ImportOutcome.Failed(ImportOutcome.Reason.SERVER)

        val matched = resolve.results.filter { it.matched }.mapNotNull { it.track }
        if (matched.isEmpty()) {
            return ImportOutcome.Done(tracked.title, lines.size, 0, 0, 0)
        }

        val commit = runCatching { client.dmu.importCommit(ImportCommitRequest(matched)) }.getOrNull()
            ?: return ImportOutcome.Failed(ImportOutcome.Reason.SERVER)
        if (commit.status != "ok") return ImportOutcome.Failed(ImportOutcome.Reason.SERVER)

        return ImportOutcome.Done(
            playlist = tracked.title,
            lines = lines.size,
            resolved = resolve.matched,
            added = commit.added,
            queued = commit.queued,
        )
    }

    private fun PlaylistFetch.Reason.asImportReason(): ImportOutcome.Reason = when (this) {
        PlaylistFetch.Reason.VPN -> ImportOutcome.Reason.VPN
        PlaylistFetch.Reason.PRIVATE -> ImportOutcome.Reason.PRIVATE
        PlaylistFetch.Reason.EMPTY -> ImportOutcome.Reason.EMPTY
        PlaylistFetch.Reason.UPSTREAM -> ImportOutcome.Reason.UPSTREAM
        PlaylistFetch.Reason.NETWORK -> ImportOutcome.Reason.NETWORK
    }

    companion object {
        /**
         * Сколько строк за один импорт. Сервер ищет каждую строку в каталоге,
         * поэтому потолок общий с `yandex/all`; больше — это уже очередь на минуты.
         */
        const val LIMIT = 100
    }
}
