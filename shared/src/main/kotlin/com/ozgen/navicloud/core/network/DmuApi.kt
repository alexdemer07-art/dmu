package com.ozgen.navicloud.core.network

import com.ozgen.navicloud.core.network.dto.ArtistPageResponse
import com.ozgen.navicloud.core.network.dto.HomeResponse
import com.ozgen.navicloud.core.network.dto.ImportCommitRequest
import com.ozgen.navicloud.core.network.dto.ImportCommitResponse
import com.ozgen.navicloud.core.network.dto.ImportResolveResponse
import com.ozgen.navicloud.core.network.dto.ImportTextRequest
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query

/**
 * Наш `/api/…` (каталог, лайки, импорт) — не Subsonic. Авторизация та же:
 * клиент подставляет `u`+`t`+`s` тем же interceptor'ом, что и для `/rest`.
 */
interface DmuApi {

    /** Главная: серверные полки (новинки, жанры, чарты); `force` пересобирает кэш. */
    @GET("home")
    suspend fun home(@Query("force") force: Boolean = false): HomeResponse

    /** Экран артиста: полная дискография, Deezer-топ и похожие. */
    @GET("artist/{id}")
    suspend fun artistPage(@Path("id") id: String): ArtistPageResponse

    @POST("import/resolve")
    suspend fun importResolve(@Body body: ImportTextRequest): ImportResolveResponse

    @POST("import/commit")
    suspend fun importCommit(@Body body: ImportCommitRequest): ImportCommitResponse
}
