package com.ozgen.navicloud.core.network.dto

import kotlinx.serialization.Serializable

/** Ответ `/api/artist/{id}`: вся дискография Deezer, топ и похожие. */
@Serializable
data class ArtistPageResponse(
    val status: String? = null,
    val error: String? = null,
    val artist: ArtistDto? = null,
    val albums: List<AlbumDto> = emptyList(),
    val top: List<SongDto> = emptyList(),
    val similar: List<ArtistDto> = emptyList(),
) {
    val failed: Boolean get() = status == "failed"
}
