package com.ozgen.navicloud.core.network

import com.ozgen.navicloud.core.network.dto.ImportCommitRequest
import com.ozgen.navicloud.core.network.dto.ImportCommitResponse
import com.ozgen.navicloud.core.network.dto.ImportResolveResponse
import com.ozgen.navicloud.core.network.dto.ImportTextRequest
import retrofit2.http.Body
import retrofit2.http.POST

/**
 * Наш `/api/…` (каталог, лайки, импорт) — не Subsonic. Авторизация та же:
 * клиент подставляет `u`+`t`+`s` тем же interceptor'ом, что и для `/rest`.
 */
interface DmuApi {

    @POST("import/resolve")
    suspend fun importResolve(@Body body: ImportTextRequest): ImportResolveResponse

    @POST("import/commit")
    suspend fun importCommit(@Body body: ImportCommitRequest): ImportCommitResponse
}
