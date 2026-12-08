package com.ozgen.navicloud.core.network

import com.ozgen.navicloud.core.network.dto.ImportResolveResponse
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonPrimitive
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/**
 * Ответ `/api/import/resolve` в той форме, что реально приходит с сервера.
 * Фикстура — настоящий ответ (прод 2026-12-08) на две строки: сервер не отдавал
 * `status`, клиент читал его как «отказ» и любой импорт по ссылке падал с
 * «Сервер не принял импорт». `null` и `ok` — успех, `failed` — отказ.
 */
class ImportResolveDtoTest {

    private val json = Json {
        ignoreUnknownKeys = true
        coerceInputValues = true
        explicitNulls = false
    }

    @Test
    fun responseWithoutStatusIsAccepted() {
        val payload = """
            {"results":[
              {"line":{"artist":"Сплин","title":"Романс"},"matched":true,"score":7,
               "track":{"id":"1","title":"Романс","artist":"Сплин"},"error":null},
              {"line":{"artist":"Нет","title":"Такого"},"matched":false,"score":0,
               "track":null,"error":null}
            ],"total":2,"matched":1,"not_found":1}
        """.trimIndent()

        val resolve = json.decodeFromString<ImportResolveResponse>(payload)

        assertTrue(resolve.accepted)
        assertEquals(2, resolve.total)
        assertEquals(1, resolve.matched)
        assertEquals("1", resolve.results.first().track?.get("id")?.jsonPrimitive?.content)
    }

    @Test
    fun explicitOkAndFailedAreRespected() {
        assertTrue(json.decodeFromString<ImportResolveResponse>("""{"status":"ok","results":[]}""").accepted)
        assertFalse(
            json.decodeFromString<ImportResolveResponse>("""{"status":"failed","error":"boom"}""").accepted,
        )
    }

    @Test
    fun emptyObjectIsAcceptedButHasNothingToAdd() {
        val resolve = json.decodeFromString<ImportResolveResponse>("{}")
        assertTrue(resolve.accepted)
        assertTrue(resolve.results.isEmpty())
    }
}
