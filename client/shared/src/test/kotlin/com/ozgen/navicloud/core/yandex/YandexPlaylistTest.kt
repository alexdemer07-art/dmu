package com.ozgen.navicloud.core.yandex

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertNull
import kotlin.test.assertTrue

/**
 * Разбор ссылок и ответа Яндекса. Фикстура — урезанный реальный ответ
 * `GET /playlist/lk.…` (324 трека, тут три).
 */
class YandexPlaylistTest {

    @Test
    fun uuidLinkParsedWithShareQueryAndWithoutScheme() {
        val link = "https://music.yandex.ru/playlists/lk.917eb36c-f49c-43b6-9ac9-44a33490fa2a" +
            "?utm_medium=copy_link&ref_id=7ba3db94-7354-4b8b-8657-b99558d96310"
        assertEquals(
            PlaylistRef.ByUuid("lk.917eb36c-f49c-43b6-9ac9-44a33490fa2a"),
            YandexPlaylist.parseRef(link),
        )
        assertEquals(
            PlaylistRef.ByUuid("ge.6d20b811-0be0-4d67-8f69-c53a8b16b8e0"),
            YandexPlaylist.parseRef("music.yandex.ru/playlists/ge.6d20b811-0be0-4d67-8f69-c53a8b16b8e0"),
        )
    }

    @Test
    fun ownerLinkParsed() {
        assertEquals(
            PlaylistRef.ByOwner(owner = "yamusic-top", kind = "1030"),
            YandexPlaylist.parseRef("https://music.yandex.ru/users/yamusic-top/playlists/1030"),
        )
    }

    @Test
    fun albumTrackAndForeignLinksRejected() {
        assertNull(YandexPlaylist.parseRef("https://music.yandex.ru/album/8843397/track/58352430"))
        assertNull(YandexPlaylist.parseRef("https://music.yandex.ru/track/58352430"))
        assertNull(YandexPlaylist.parseRef("https://youtube.com/playlist?list=abc"))
        assertNull(YandexPlaylist.parseRef("не ссылка"))
        assertNull(YandexPlaylist.parseRef(""))
    }

    @Test
    fun tracksBecomeArtistTitleLinesAndDuplicatesCollapse() {
        val payload = """
            {"result":{"title":"Дорога","tracks":[
              {"track":{"title":"This Ain't A Scene","artists":[{"name":"Fall Out Boy"}]}},
              {"track":{"title":"Не Stop Rock'n'roll","artists":[{"name":"сборник"}]}},
              {"track":{"title":"Silver for Monsters","artists":[{"name":"Братство Атома"},{"name":"Второй"}]}},
              {"track":{"title":"","artists":[{"name":"Без названия"}]}},
              {"track":{"title":"Питер–Воронеж","artists":[]}},
              {"track":{"title":"This Ain't A Scene","artists":[{"name":"Fall Out Boy"}]}}
            ]}}
        """.trimIndent()
        val tracks = YandexPlaylist.toLines(payload)!!
        assertEquals("Дорога", tracks.title)
        assertEquals(6, tracks.total)
        assertEquals(
            listOf(
                "Fall Out Boy - This Ain't A Scene",
                "сборник - Не Stop Rock'n'roll",
                "Братство Атома, Второй - Silver for Monsters",
            ),
            tracks.lines,
        )
    }

    @Test
    fun emptyPlaylistIsNotAnErrorForParser() {
        val tracks = YandexPlaylist.toLines("""{"result":{"title":"Пусто","tracks":[]}}""")!!
        assertEquals(0, tracks.lines.size)
        assertEquals("Пусто", tracks.title)
    }

    @Test
    fun brokenPayloadGivesNull() {
        assertNull(YandexPlaylist.toLines("<html>not json</html>"))
        assertNull(YandexPlaylist.toLines("""{"error":{"name":"not-found"}}"""))
    }

    @Test
    fun linesAreCappedAtThreeHundred() {
        val items = (1..350).joinToString(",") {
            """{"track":{"title":"Песня $it","artists":[{"name":"Артист $it"}]}}"""
        }
        val tracks = YandexPlaylist.toLines("""{"result":{"tracks":[$items]}}""")!!
        assertEquals(YandexPlaylist.MAX_TRACKS, tracks.lines.size)
        assertEquals(350, tracks.total)
        assertTrue(tracks.lines.first().startsWith("Артист 1 - "))
    }

    @Test
    fun statusCodesMapToReasons() {
        fun fetchWith(code: Int, body: String = "{}"): PlaylistFetch =
            YandexPlaylist.fetch(
                client = FakeHttp.client(code, body),
                ref = PlaylistRef.ByUuid("lk.917eb36c-f49c-43b6-9ac9-44a33490fa2a"),
                userAgent = "DMU-test",
            )

        assertEquals(PlaylistFetch.Reason.VPN, (fetchWith(451) as PlaylistFetch.Failed).reason)
        assertEquals(PlaylistFetch.Reason.PRIVATE, (fetchWith(404) as PlaylistFetch.Failed).reason)
        assertEquals(PlaylistFetch.Reason.PRIVATE, (fetchWith(403) as PlaylistFetch.Failed).reason)
        assertEquals(PlaylistFetch.Reason.UPSTREAM, (fetchWith(500) as PlaylistFetch.Failed).reason)
        assertEquals(
            PlaylistFetch.Reason.EMPTY,
            (fetchWith(200, """{"result":{"tracks":[]}}""") as PlaylistFetch.Failed).reason,
        )
        assertIs<PlaylistFetch.Ok>(
            fetchWith(200, """{"result":{"title":"t","tracks":[{"track":{"title":"a","artists":[{"name":"b"}]}}]}}"""),
        )
    }
}
