package com.ozgen.navicloud.core.network.dto

import kotlinx.serialization.Serializable

/** Ответ `/api/home`: серверные полки Главной. */
@Serializable
data class HomeResponse(
    val status: String? = null,
    val error: String? = null,
    val shelves: List<HomeShelfDto> = emptyList(),
) {
    val failed: Boolean get() = status == "failed"
}

@Serializable
data class HomeShelfDto(
    val key: String = "",
    val kind: String = "",
    val genre: String? = null,
    val title: String = "",
    val songs: List<SongDto> = emptyList(),
    val subgenres: List<String> = emptyList(),
)
