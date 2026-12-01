package com.ozgen.navicloud.core.model

import kotlin.test.Test
import kotlin.test.assertEquals

/** Строка под волной: что показываем и когда молчим. */
class WaveNoteTest {

    @Test
    fun noSeedMeansNoLine() {
        assertEquals(WaveNote.None, waveNote(null))
    }

    @Test
    fun chartModeExplainsMissingHistory() {
        assertEquals(WaveNote.ChartHint, waveNote(WaveSeed(mode = "chart")))
    }

    @Test
    fun chartWinsOverTags() {
        val seed = WaveSeed(mode = "chart", tags = listOf("rock"))
        assertEquals(WaveNote.ChartHint, waveNote(seed))
    }

    @Test
    fun emptyTagsDoNotDrawAnEmptyLine() {
        assertEquals(WaveNote.None, waveNote(WaveSeed(mode = "history")))
        assertEquals(WaveNote.None, waveNote(WaveSeed(mode = "history", tags = listOf(" ", ""))))
    }

    @Test
    fun tagsAreTrimmedAndDeduplicated() {
        val seed = WaveSeed(mode = "history", tags = listOf(" rock ", "rock", "", "punk"))
        assertEquals(WaveNote.Tags(listOf("rock", "punk")), waveNote(seed))
    }

    @Test
    fun artistModeAlsoExplainsItself() {
        val seed = WaveSeed(mode = "artist", tags = listOf("поп"))
        assertEquals(WaveNote.Tags(listOf("поп")), waveNote(seed))
    }
}
