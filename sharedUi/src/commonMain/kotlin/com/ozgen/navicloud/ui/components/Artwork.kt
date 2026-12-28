package com.ozgen.navicloud.ui.components

import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import coil3.compose.AsyncImage
import coil3.request.ImageRequest
import coil3.request.crossfade
import coil3.compose.LocalPlatformContext
import com.ozgen.navicloud.ui.res.Res
import com.ozgen.navicloud.ui.res.dance_01
import org.jetbrains.compose.resources.painterResource

/**
 * Resolves a Subsonic coverArt id (+ optional pixel size) to an authenticated URL
 * ve Coil için SABİT cache anahtarı üretir. URL'deki auth salt'ı her uygulama
 * açılışında değiştiği için URL disk cache anahtarı olarak kullanılamaz.
 */
class ArtResolver(
    private val serverId: Long,
    private val urlFor: (String, Int?) -> String?,
) {
    fun url(coverArt: String?, sizePx: Int?): String? = coverArt?.let { urlFor(it, sizePx) }
    // `art3` — версия ключа. Пока сервер отвечал 200 с ошибкой внутри, Coil
    // кэшировал эту «картинку» и плитка навсегда оставалась пустой; смена
    // префикса заставляет перезагрузить всё, не вычищая кэш руками. art3:
    // подкасты (`pd_...`) раньше били в getCoverArt и кэшировали заглушку.
    fun cacheKey(coverArt: String?, sizePx: Int? = null): String? =
        coverArt?.let { "art3:$serverId:$it:${sizePx ?: "full"}" }

    /**
     * Sanatçı foto'su (Last.fm/Navidrome proxy) için SABİT cache anahtarı. URL değil artistId'ye
     * bağlanır — proxy URL'i auth salt'ı yüzünden her açılışta değişir, URL'yle cache tutmazdı.
     */
    fun artistImageCacheKey(artistId: String): String = "artistimg:$serverId:$artistId"
}

val LocalArtResolver = staticCompositionLocalOf { ArtResolver(0L) { _, _ -> null } }

/** Обложка с единым фолбэком: dance_01 показывается, если URL нет или загрузка упала. */
@Composable
fun CoverArtImage(
    url: String?,
    cacheKey: String?,
    modifier: Modifier = Modifier,
    contentScale: ContentScale = ContentScale.Crop,
    useCrossfade: Boolean = true,
) {
    val fallback = painterResource(Res.drawable.dance_01)
    if (url.isNullOrBlank()) {
        Image(
            painter = fallback,
            contentDescription = null,
            contentScale = contentScale,
            modifier = modifier,
        )
        return
    }
    val request = ImageRequest.Builder(LocalPlatformContext.current)
        .data(url)
        .apply {
            if (!cacheKey.isNullOrBlank()) {
                diskCacheKey(cacheKey)
                memoryCacheKey(cacheKey)
            }
            if (useCrossfade) crossfade(true)
        }
        .build()
    AsyncImage(
        model = request,
        contentDescription = null,
        contentScale = contentScale,
        error = fallback,
        fallback = fallback,
        modifier = modifier,
    )
}

@Composable
fun Artwork(
    coverArt: String?,
    modifier: Modifier = Modifier,
    sizePx: Int? = 300,
    cornerRadius: Dp = 8.dp,
) {
    val resolver = LocalArtResolver.current
    val url = resolver.url(coverArt, sizePx)
    Box(
        modifier = modifier.clip(RoundedCornerShape(cornerRadius)),
        contentAlignment = Alignment.Center,
    ) {
        CoverArtImage(
            url = url,
            cacheKey = resolver.cacheKey(coverArt, sizePx),
            modifier = Modifier.fillMaxSize(),
            contentScale = ContentScale.Crop,
        )
    }
}
