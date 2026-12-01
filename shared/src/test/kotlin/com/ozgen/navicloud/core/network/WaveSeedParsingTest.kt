package com.ozgen.navicloud.core.network

import com.ozgen.navicloud.core.network.dto.SubsonicEnvelope
import com.ozgen.navicloud.data.toModel
import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

/**
 * Разбор `/rest/wave`: seed необязателен. Старая сборка сервера его не отдаёт
 * вовсе, и экран не должен из-за этого падать.
 */
class WaveSeedParsingTest {

    // Настройки как в проде (AppModule.provideJson)
    private val json = Json {
        ignoreUnknownKeys = true
        coerceInputValues = true
        explicitNulls = false
    }

    private fun wave(body: String) =
        json.decodeFromString(SubsonicEnvelope.serializer(), body).response.wave

    @Test
    fun seedIsParsedWithModeArtistsAndTags() {
        val wave = wave(
            """{"subsonic-response":{"status":"ok","wave":{
              "song":[{"id":"tr_1","title":"Группа крови","duration":240}],
              "seed":{"mode":"history",
                "artists":[{"id":"ar_1","name":"Кино","from":"like"}],
                "chart_used":false,"tags":["русский рок","пост-панк"]}
            }}}""".trimIndent(),
        )!!
        assertEquals(1, wave.song.size)
        val seed = wave.seed!!
        assertEquals("history", seed.mode)
        assertEquals(listOf("русский рок", "пост-панк"), seed.tags)
        assertFalse(seed.chartUsed)
        assertEquals("Кино", seed.artists.single().name)
    }

    @Test
    fun oldServerWithoutSeedParses() {
        val wave = wave(
            """{"subsonic-response":{"status":"ok","wave":{"song":[{"id":"tr_1","title":"x"}]}}}""",
        )!!
        assertEquals(1, wave.song.size)
        assertNull(wave.seed)
    }

    @Test
    fun explicitNullSeedParses() {
        val wave = wave(
            """{"subsonic-response":{"status":"ok","wave":{"song":[],"seed":null}}}""",
        )!!
        assertTrue(wave.song.isEmpty())
        assertNull(wave.seed)
    }

    @Test
    fun unknownSeedFieldsDoNotBreakParsing() {
        val wave = wave(
            """{"subsonic-response":{"status":"ok","wave":{"song":[],"seed":{"mode":"chart","future":[1,2]}}}}""",
        )!!
        assertEquals("chart", wave.seed?.mode)
    }

    @Test
    fun seedMapsToModel() {
        val seed = wave(
            """{"subsonic-response":{"status":"ok","wave":{"song":[],"seed":{"mode":"artist","tags":["rock"]}}}}""",
        )!!.seed!!.toModel()
        assertEquals("artist", seed.mode)
        assertEquals(listOf("rock"), seed.tags)
    }
}
