package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.HomeShelf
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.core.network.dto.HomeResponse
import com.ozgen.navicloud.i18n.I18n
import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/** Контракт `/api/home` и локализация заголовков полок. */
class HomeShelvesTest {

    private val json = Json {
        ignoreUnknownKeys = true
        coerceInputValues = true
        explicitNulls = false
    }

    private fun song(id: String) = Song(
        id = id, title = "Song $id", album = null, albumId = null, artist = "Artist",
        artistId = null, coverArt = null, duration = 180, track = null, discNumber = null,
        year = null, bitRate = null, suffix = null, contentType = null, size = null,
        starred = false,
    )

    @Test
    fun `home response parses shelves songs and ignores unknown fields`() {
        val body = """
            {"status":"ok","shelves":[
              {"key":"new_releases","kind":"new_releases","genre":null,"title":"Новинки",
               "songs":[{"id":"tr_1","title":"One","artist":"A","duration":200,"future":1}],
               "unknownTop":true},
              {"key":"genre:Pop","kind":"genre","genre":"Pop","title":"Pop","songs":[]}
            ],"extra":42}
        """.trimIndent()
        val response = json.decodeFromString(HomeResponse.serializer(), body)
        assertFalse(response.failed)
        assertEquals(2, response.shelves.size)
        assertEquals("new_releases", response.shelves[0].key)
        assertEquals(listOf("tr_1"), response.shelves[0].songs.map { it.id })
        assertEquals("Pop", response.shelves[1].genre)
    }

    @Test
    fun `failed home response carries the server error`() {
        val response = json.decodeFromString(
            HomeResponse.serializer(),
            """{"status":"failed","error":"Deezer unavailable"}""",
        )
        assertTrue(response.failed)
        assertEquals("Deezer unavailable", response.error)
        assertTrue(response.shelves.isEmpty())
    }

    @Test
    fun `known shelf keys are localized and unknown fall back to server title`() {
        val strings = I18n.strings
        fun shelf(key: String, genre: String? = null, title: String = "fallback") =
            HomeShelf(key, if (genre != null) "genre" else "chart", genre, title, listOf(song("tr_1")))

        assertEquals(strings.homeNewReleasesTitle, homeShelfTitle(shelf("new_releases"), strings))
        assertEquals(strings.homeChartWorld, homeShelfTitle(shelf("chart:world"), strings))
        assertEquals(strings.homeChartRussia, homeShelfTitle(shelf("chart:russia"), strings))
        assertEquals(strings.homeGenreRockAlt, homeShelfTitle(shelf("genre:Rock & Alternative", "Rock & Alternative"), strings))
        assertEquals(strings.homeGenreChanson, homeShelfTitle(shelf("genre:Chanson", "Chanson"), strings))
        assertEquals("Какой-то новый жанр", homeShelfTitle(shelf("genre:New", "New", "Какой-то новый жанр"), strings))
        assertEquals("Сырой заголовок", homeShelfTitle(shelf("mystery", title = "Сырой заголовок"), strings))
    }
}
