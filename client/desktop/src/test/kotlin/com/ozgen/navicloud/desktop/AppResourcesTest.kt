package com.ozgen.navicloud.desktop

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull

/**
 * Значки приложения берутся из ресурсов classpath. Однажды это уже ломалось молча:
 * загрузчик возвращал null, ветка с TrayIcon не выполнялась вообще — значка в трее
 * не было, а иконка окна тихо подменялась оранжевым квадратом.
 */
class AppResourcesTest {

    @Test
    fun trayIconIsOnTheClasspath() {
        assertNotNull(
            appResourceStream("navicloud-tray.png"),
            "иконка трея не находится в classpath",
        )
    }

    @Test
    fun windowIconIsOnTheClasspath() {
        assertNotNull(
            appResourceStream("navicloud-icon.png"),
            "иконка окна не находится в classpath",
        )
    }

    @Test
    fun trayIconDecodes() {
        val img = appImage("navicloud-tray.png")
        assertNotNull(img, "иконка трея не декодируется")
        assertEquals(64, img.width)
    }

    @Test
    fun scaledIconIsExactSquare() {
        val src = appImage("navicloud-icon.png")
        assertNotNull(src)
        val out = scaleIcon(src, 16)
        assertEquals(16, out.width)
        assertEquals(16, out.height)
    }
}
