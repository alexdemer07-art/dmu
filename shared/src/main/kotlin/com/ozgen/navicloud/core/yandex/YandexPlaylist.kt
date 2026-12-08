package com.ozgen.navicloud.core.yandex

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * Импорт плейлиста Яндекс Музыки по ссылке.
 *
 * Почему на клиенте, а не на сервере: `api.music.yandex.net` отдаёт 451 любой
 * запрос с не-российского IP (наш VPS в Эстонии), а с заголовком `Origin`
 * (браузер) — 403. Российский IP есть только у устройства, поэтому ссылку
 * разбирает и забирает клиент, а сервер получает уже готовый список
 * «Артист - Название» через существующий `/api/import/resolve`.
 */
sealed interface PlaylistRef {
    /** `music.yandex.ru/playlists/lk.<uuid>` — ссылка «поделиться» из приложения. */
    data class ByUuid(val uuid: String) : PlaylistRef

    /** `music.yandex.ru/users/<логин>/playlists/<kind>` — канонический вид. */
    data class ByOwner(val owner: String, val kind: String) : PlaylistRef
}

/** Что удалось вытащить из плейлиста. */
data class PlaylistTracks(
    val title: String?,
    /** Сколько треков было в ответе до отбраковки и дедупа. */
    val total: Int,
    val lines: List<String>,
)

/** Чем закончился запрос к Яндексу. Причина важна: по ней UI выбирает текст. */
sealed interface PlaylistFetch {
    data class Ok(val tracks: PlaylistTracks) : PlaylistFetch

    data class Failed(val reason: Reason) : PlaylistFetch

    enum class Reason {
        /** 451: Яндекс не отдаёт музыку за пределами РФ — выключи VPN. */
        VPN,

        /** 404/401/403: плейлист приватный, чужой или это «Мне нравится». */
        PRIVATE,

        /** Ответ был, но треков с артистом и названием в нём нет. */
        EMPTY,

        /** 5xx или нечитаемый JSON. */
        UPSTREAM,

        /** Сеть недоступна: таймаут, обрыв, DNS. */
        NETWORK,
    }
}

object YandexPlaylist {

    /** Старый (публичный, без токена) хост каталога. Проверено: публичный плейлист отдаётся анонимно. */
    const val API = "https://api.music.yandex.net"

    /** Больше не берём: длинный плейлист = длинный resolve на сервере. */
    const val MAX_TRACKS = 300

    private const val TIMEOUT_SECONDS = 15L

    private val json = Json { ignoreUnknownKeys = true; isLenient = true }

    private val segment = Regex("^[A-Za-z0-9._-]{4,}$")

    /** Ссылка на плейлист или null, если это не плейлист. */
    fun parseRef(raw: String): PlaylistRef? {
        val text = raw.trim()
        if (text.isEmpty()) return null
        val withScheme = if (text.startsWith("http://") || text.startsWith("https://")) text else "https://$text"
        val url = withScheme.toHttpUrlOrNull() ?: return null
        val host = url.host.lowercase()
        val isYandex = host == "yandex.ru" || host == "yandex.com" || host.endsWith(".yandex.ru") || host.endsWith(".yandex.com")
        if (!isYandex) return null

        val parts = url.pathSegments.filter { it.isNotEmpty() }
        return when {
            parts.size == 2 && parts[0] == "playlists" && segment.matches(parts[1]) ->
                PlaylistRef.ByUuid(parts[1])

            parts.size == 4 && parts[0] == "users" && parts[2] == "playlists" &&
                segment.matches(parts[1]) && segment.matches(parts[3]) ->
                PlaylistRef.ByOwner(owner = parts[1], kind = parts[3])

            else -> null
        }
    }

    /** Ответ Яндекса → строки для `/api/import/resolve`. null, если JSON не разобрался. */
    fun toLines(payload: String): PlaylistTracks? {
        val root = runCatching { json.parseToJsonElement(payload) }.getOrNull() as? JsonObject ?: return null
        val result = root["result"] as? JsonObject ?: return null
        val title = result["title"]?.jsonPrimitive?.contentOrNull
        val items = result["tracks"]?.jsonArray ?: return PlaylistTracks(title, 0, emptyList())

        val lines = LinkedHashMap<String, String>()
        for (element in items) {
            val item = element as? JsonObject ?: continue
            val track = (item["track"] as? JsonObject) ?: item
            val artist = (track["artists"] as? kotlinx.serialization.json.JsonArray)
                ?.mapNotNull { (it as? JsonObject)?.get("name")?.jsonPrimitive?.contentOrNull?.trim() }
                ?.filter { it.isNotEmpty() }
                ?.joinToString(", ")
                .orEmpty()
            val name = track["title"]?.jsonPrimitive?.contentOrNull?.trim().orEmpty()
            if (artist.isEmpty() || name.isEmpty()) continue
            val line = "$artist - $name"
            lines.putIfAbsent(line.lowercase(), line)
            if (lines.size >= MAX_TRACKS) break
        }
        return PlaylistTracks(title, items.size, lines.values.toList())
    }

    /** Запрос к Яндексу. Синхронный: вызывать с `Dispatchers.IO`. */
    fun fetch(client: OkHttpClient, ref: PlaylistRef, userAgent: String): PlaylistFetch {
        val path = when (ref) {
            is PlaylistRef.ByUuid -> "/playlist/${ref.uuid}"
            is PlaylistRef.ByOwner -> "/users/${ref.owner}/playlists/${ref.kind}"
        }
        val request = Request.Builder()
            .url(API + path)
            .header("User-Agent", userAgent)
            .header("Accept", "application/json")
            .get()
            .build()
        val io = client.newBuilder()
            .connectTimeout(TIMEOUT_SECONDS, TimeUnit.SECONDS)
            .readTimeout(TIMEOUT_SECONDS, TimeUnit.SECONDS)
            .callTimeout(TIMEOUT_SECONDS * 2, TimeUnit.SECONDS)
            .build()

        return try {
            io.newCall(request).execute().use { response ->
                when {
                    response.code == 451 -> PlaylistFetch.Failed(PlaylistFetch.Reason.VPN)
                    response.code in intArrayOf(401, 403, 404) -> PlaylistFetch.Failed(PlaylistFetch.Reason.PRIVATE)
                    !response.isSuccessful -> PlaylistFetch.Failed(PlaylistFetch.Reason.UPSTREAM)
                    else -> {
                        val body = response.body?.string().orEmpty()
                        val tracks = toLines(body) ?: return PlaylistFetch.Failed(PlaylistFetch.Reason.UPSTREAM)
                        if (tracks.lines.isEmpty()) PlaylistFetch.Failed(PlaylistFetch.Reason.EMPTY)
                        else PlaylistFetch.Ok(tracks)
                    }
                }
            }
        } catch (_: IOException) {
            PlaylistFetch.Failed(PlaylistFetch.Reason.NETWORK)
        }
    }
}
