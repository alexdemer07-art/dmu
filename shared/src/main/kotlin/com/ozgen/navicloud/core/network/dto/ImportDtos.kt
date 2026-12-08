package com.ozgen.navicloud.core.network.dto

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject

/**
 * `/api/import/resolve` и `/api/import/commit`: сервер ищет строки в каталоге
 * и кладёт найденное в библиотеку. Карточку трека не разбираем — она уходит
 * обратно в `commit` как есть ([JsonObject]).
 */
@Serializable
data class ImportTextRequest(
    val text: String,
    val limit: Int = 100,
)

@Serializable
data class ImportResolveResponse(
    /**
     * Раньше сервер поле не отдавал, а читалось оно как «отказ». Теперь отдаёт
     * `ok`, но старые сборки сервера всё ещё могут его не прислать — поэтому
     * `null` тоже считается успехом, а не провалом.
     */
    val status: String? = null,
    val results: List<ImportResultDto> = emptyList(),
    val total: Int = 0,
    val matched: Int = 0,
    @SerialName("not_found") val notFound: Int = 0,
    val error: String? = null,
) {
    /** Ответ принят: либо явный `ok`, либо сервер, который `status` не заполняет. */
    val accepted: Boolean get() = status == null || status == "ok"
}

@Serializable
data class ImportResultDto(
    val matched: Boolean = false,
    val score: Int = 0,
    val track: JsonObject? = null,
)

@Serializable
data class ImportCommitRequest(val tracks: List<JsonObject>)

@Serializable
data class ImportCommitResponse(
    val status: String = "failed",
    val added: Int = 0,
    val skipped: Int = 0,
    val queued: Int = 0,
    val error: String? = null,
)
