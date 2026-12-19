package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.network.dto.ArtistPageResponse
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.playback.artistRadioContext
import com.ozgen.navicloud.playback.continuationFor
import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/** Контракт `/api/artist/{id}` и контекст радио артиста. */
class ArtistPageTest {

    private val json = Json {
        ignoreUnknownKeys = true
        coerceInputValues = true
        explicitNulls = false
    }

    @Test
    fun `artist page parses discography top and similar`() {
        val body = """
            {"status":"ok",
             "artist":{"id":"ar_27","name":"AC/DC","artistImageUrl":"http://pic","albumCount":2},
             "albums":[
               {"id":"al_200","name":"Back In Black","artist":"AC/DC","artistId":"ar_27","coverArt":"al_200","songCount":10,"duration":0,"year":1980},
               {"id":"al_100","name":"Highway To Hell","artist":"AC/DC","artistId":"ar_27","coverArt":"al_100","songCount":10,"duration":0,"year":1979}
             ],
             "top":[{"id":"tr_301","title":"Highway to Hell","artist":"AC/DC","artistId":"ar_27","duration":200}],
             "similar":[{"id":"ar_99","name":"Led Zeppelin","artistImageUrl":"http://pic/99","albumCount":0}],
             "unknown":1}
        """.trimIndent()
        val response = json.decodeFromString(ArtistPageResponse.serializer(), body)
        assertFalse(response.failed)
        assertEquals("AC/DC", response.artist?.name)
        assertEquals(listOf("Back In Black", "Highway To Hell"), response.albums.map { it.name })
        assertEquals(listOf("tr_301"), response.top.map { it.id })
        assertEquals("Led Zeppelin", response.similar.single().name)
    }

    @Test
    fun `failed artist page carries server error`() {
        val response = json.decodeFromString(
            ArtistPageResponse.serializer(),
            """{"status":"failed","error":"Deezer unavailable"}""",
        )
        assertTrue(response.failed)
        assertEquals("Deezer unavailable", response.error)
    }

    @Test
    fun `artist radio keeps the artist seed in exactly the wave context`() {
        val context = artistRadioContext("ar_27")
        assertEquals(PlaybackContext.Wave(seedArtistId = "ar_27"), context)
        assertEquals(context, context.continuationFor("ar_other"))
    }
}
