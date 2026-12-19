package com.ozgen.navicloud.desktop

import java.awt.RenderingHints
import java.awt.image.BufferedImage
import java.io.InputStream
import javax.imageio.ImageIO

/**
 * Ресурс из classpath приложения.
 *
 * Имя — без ведущего слэша. Слэш срезает только [Class.getResourceAsStream], а
 * `ClassLoader.getResourceAsStream("/x")` запись `x` в jar НЕ находит: возвращает
 * null без единой ошибки в лог.
 */
internal fun appResourceStream(name: String): InputStream? =
    AppResources::class.java.getResourceAsStream("/" + name.trimStart('/'))

private object AppResources

/** Картинка из ресурсов приложения, уже декодированная (null — нет или битая). */
internal fun appImage(name: String): BufferedImage? = runCatching {
    appResourceStream(name)?.use { ImageIO.read(it) }
}.getOrNull()

/**
 * Ровный квадрат нужного размера.
 *
 * `Image.getScaledInstance` отдаёт ленивый ToolkitImage: AWT-TrayIcon с таким
 * объектом на Windows может нарисовать пустышку. Поэтому пересобираем в
 * BufferedImage сами.
 */
internal fun scaleIcon(src: BufferedImage, size: Int): BufferedImage {
    val dst = BufferedImage(size, size, BufferedImage.TYPE_INT_ARGB)
    val g = dst.createGraphics()
    try {
        g.setRenderingHint(RenderingHints.KEY_INTERPOLATION, RenderingHints.VALUE_INTERPOLATION_BILINEAR)
        g.setRenderingHint(RenderingHints.KEY_RENDERING, RenderingHints.VALUE_RENDER_QUALITY)
        g.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON)
        g.drawImage(src, 0, 0, size, size, null)
    } finally {
        g.dispose()
    }
    return dst
}
