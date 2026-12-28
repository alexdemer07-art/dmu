package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.StatsPeriod
import com.ozgen.navicloud.core.network.ListenRequest
import com.ozgen.navicloud.core.network.dto.StatsResponse
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class StatsMappingTest {
    private val json = Json {
        ignoreUnknownKeys = true
        coerceInputValues = true
        explicitNulls = false
    }

    @Test
    fun `stats response maps summary tops activity and changes`() {
        val body = """
            {
              "status":"ok","period":"month",
              "from":"2026-12-01","to":"2026-12-22",
              "previous_from":"2026-11-01","previous_to":"2026-11-22",
              "has_previous":true,
              "summary":{"seconds":3600,"minutes":60.0,"plays":12,"unique_tracks":8,"unique_artists":5},
              "top_genres":[{"name":"Rock","seconds":1800,"share":0.5,"delta_share":0.1}],
              "top_artists":[{"artist_id":"ar_1","name":"Alpha","cover_art":"ar_1","plays":5,"seconds":2000}],
              "top_tracks":[{"track_id":"tr_1","title":"First","artist":"Alpha","artist_id":"ar_1","cover_art":"tr_1","duration":200,"plays":3,"seconds":600}],
              "activity":{"granularity":"day","points":[{"key":"2026-12-01","seconds":600}]},
              "changes":{
                "genres":[{"name":"Rock","share":0.5,"previous_share":0.4,"delta_share":0.1}],
                "new_artists":[{"artist_id":"ar_2","name":"Beta","cover_art":"ar_2","plays":1,"seconds":180}]
              }
            }
        """.trimIndent()
        val dto = json.decodeFromString(StatsResponse.serializer(), body)
        assertFalse(dto.failed)

        val stats = dto.toModel()
        assertEquals(StatsPeriod.MONTH, stats.period)
        assertEquals(60.0, stats.summary.minutes)
        assertEquals(8, stats.summary.uniqueTracks)
        assertEquals("Rock", stats.topGenres.single().name)
        assertEquals("Alpha", stats.topArtists.single().name)
        assertEquals("tr_1", stats.topTracks.single().id)
        assertEquals("First", stats.topTracks.single().toSong().title)
        assertEquals("2026-12-01", stats.activity.points.single().key)
        assertEquals(0.1, stats.changes.genres.single().deltaShare)
        assertEquals("Beta", stats.changes.newArtists.single().name)
        assertTrue(stats.hasPrevious)
    }

    @Test
    fun `stats response tolerates missing collections and failed status`() {
        val dto = json.decodeFromString(
            StatsResponse.serializer(),
            """{"status":"failed","error":"nope"}""",
        )
        assertTrue(dto.failed)
        val stats = dto.toModel()
        assertEquals(StatsPeriod.MONTH, stats.period)
        assertEquals(0, stats.summary.seconds)
        assertTrue(stats.topGenres.isEmpty())
        assertTrue(stats.topTracks.isEmpty())
    }

    @Test
    fun `qualified listen request carries the flag over the wire`() {
        val encoded = json.encodeToString(
            ListenRequest(trackId = "tr_1", seconds = 30, qualified = true),
        )
        assertTrue(encoded.contains("\"qualified\":true"))
    }
}
