package com.ozgen.navicloud.data

import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** Локальное зеркало запретов и очередь отправки. */
class DislikeStateTest {

    private val json = Json

    @Test
    fun tapIsVisibleBeforeTheServerAnswers() {
        val state = DislikeState().withChange("tr_1", disliked = true)
        assertEquals(listOf("tr_1"), state.ids)
        assertEquals(listOf(DislikeEntry("tr_1", true)), state.pending)
    }

    @Test
    fun undoReplacesTheQueuedAction() {
        val state = DislikeState().withChange("tr_1", true).withChange("tr_1", false)
        assertTrue(state.ids.isEmpty())
        assertEquals(listOf(DislikeEntry("tr_1", false)), state.pending)
    }

    @Test
    fun confirmationDropsOnlyItsOwnAction() {
        val queued = DislikeState().withChange("tr_1", true).withChange("tr_1", false)
        // Подтверждение старого нажатия не должно стирать новое.
        val afterOld = queued.withoutPending("tr_1", true)
        assertEquals(listOf(DislikeEntry("tr_1", false)), afterOld.pending)
        assertTrue(afterOld.withoutPending("tr_1", false).pending.isEmpty())
    }

    @Test
    fun stateSurvivesTheCacheRoundTrip() {
        val state = DislikeState().withChange("tr_1", true)
        val raw = json.encodeToString(DislikeState.serializer(), state)
        assertEquals(state, json.decodeFromString(DislikeState.serializer(), raw))
    }

    @Test
    fun emptyJsonReadsAsEmptyState() {
        assertEquals(DislikeState(), json.decodeFromString(DislikeState.serializer(), "{}"))
    }
}
