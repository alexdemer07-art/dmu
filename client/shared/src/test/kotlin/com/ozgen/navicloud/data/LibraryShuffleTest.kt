package com.ozgen.navicloud.data

import com.ozgen.navicloud.core.model.Song
import kotlin.test.Test
import kotlin.test.assertEquals

class LibraryShuffleTest {

    private fun song(id: String) = Song(
        id = id, title = id, album = null, albumId = null, artist = null, artistId = null,
        coverArt = null, duration = 180, track = null, discNumber = null, year = null,
        bitRate = null, suffix = null, contentType = null, size = null, starred = true,
    )

    @Test
    fun `online library shuffle plays only liked songs even with other downloads`() {
        val starred = listOf(song("tr_1"), song("tr_2"))
        val downloads = listOf(song("tr_1"), song("tr_foreign"))
        val out = libraryShuffleSongs(starred, downloads, offline = false)
        assertEquals(listOf("tr_1", "tr_2"), out.map { it.id })
    }

    @Test
    fun `offline library shuffle filters downloads to liked songs`() {
        val starred = listOf(song("tr_1"), song("tr_2"))
        val downloads = listOf(song("tr_2"), song("tr_foreign"), song("tr_1"))
        val out = libraryShuffleSongs(starred, downloads, offline = true)
        assertEquals(listOf("tr_2", "tr_1"), out.map { it.id })
    }

    @Test
    fun `offline unknown starred falls back to downloads`() {
        val downloads = listOf(song("dl_1"))
        assertEquals(
            listOf("dl_1"),
            libraryShuffleSongs(starred = null, downloads = downloads, offline = true).map { it.id },
        )
    }

    @Test
    fun `online failed starred load falls back to downloads`() {
        val downloads = listOf(song("dl_1"))
        assertEquals(
            listOf("dl_1"),
            libraryShuffleSongs(starred = null, downloads = downloads, offline = false).map { it.id },
        )
    }

    @Test
    fun `liked list with no downloads is empty offline`() {
        val out = libraryShuffleSongs(listOf(song("tr_1")), emptyList(), offline = true)
        assertEquals(emptyList(), out.map { it.id })
    }
}
