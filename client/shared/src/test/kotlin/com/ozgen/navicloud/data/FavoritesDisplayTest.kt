package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.Song
import kotlin.test.Test
import kotlin.test.assertEquals

class FavoritesDisplayTest {

    private fun song(id: String) = Song(
        id = id, title = id, album = null, albumId = null, artist = null, artistId = null,
        coverArt = null, duration = 180, track = null, discNumber = null, year = null,
        bitRate = null, suffix = null, contentType = null, size = null, starred = true,
    )

    @Test
    fun `offline favorites come from downloaded songs even when starred cache is stale`() {
        val downloads = listOf(song("dl_1"), song("dl_2"))
        val starred = listOf(song("srv_1"))
        val out = favoritesForDisplay(starred = starred, downloads = downloads, offline = true)
        assertEquals(listOf("dl_1", "dl_2"), out.map { it.id })
    }

    @Test
    fun `offline favorites are downloads when server cache is missing`() {
        val downloads = listOf(song("dl_1"))
        val out = favoritesForDisplay(starred = null, downloads = downloads, offline = true)
        assertEquals(listOf("dl_1"), out.map { it.id })
    }

    @Test
    fun `failed starred load falls back to downloads while online mode is off`() {
        val downloads = listOf(song("dl_1"))
        val out = favoritesForDisplay(starred = null, downloads = downloads, offline = false)
        assertEquals(listOf("dl_1"), out.map { it.id })
    }

    @Test
    fun `online favorites stay the server list`() {
        val downloads = listOf(song("dl_1"))
        val starred = listOf(song("srv_1"), song("srv_2"))
        val out = favoritesForDisplay(starred = starred, downloads = downloads, offline = false)
        assertEquals(listOf("srv_1", "srv_2"), out.map { it.id })
    }

    @Test
    fun `offline with nothing downloaded is empty`() {
        val out = favoritesForDisplay(starred = listOf(song("srv_1")), downloads = emptyList(), offline = true)
        assertEquals(emptyList(), out.map { it.id })
    }
}
