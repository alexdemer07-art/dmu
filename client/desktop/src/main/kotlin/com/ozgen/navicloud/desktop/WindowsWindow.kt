package com.ozgen.navicloud.desktop

import com.sun.jna.Library
import com.sun.jna.Memory
import com.sun.jna.Native
import com.sun.jna.Pointer
import java.awt.Window

private interface DwmApi : Library {
    fun DwmSetWindowAttribute(hwnd: Pointer, attr: Int, value: Pointer, size: Int): Int
}

/**
 * Windows: тёмная шапка окна (DWM immersive dark mode), чтобы над тёмным
 * интерфейсом не было белой полосы. На прочих ОС — no-op.
 *
 * Вызывать, когда у окна уже есть нативный peer (isDisplayable). Атрибут 20 —
 * Windows 10 1903+ / Windows 11; 19 — старые сборки (undocumented).
 */
fun applyDarkTitleBar(window: Window) {
    if (!System.getProperty("os.name").orEmpty().lowercase().contains("windows")) return
    val hwnd = runCatching { Native.getWindowPointer(window) }.getOrNull() ?: return
    if (Pointer.nativeValue(hwnd) == 0L) return
    val dwm = runCatching { Native.load("dwmapi", DwmApi::class.java) }.getOrNull() ?: return
    val on = Memory(4).apply { setInt(0, 1) }
    for (attr in intArrayOf(20, 19)) {
        val hr = runCatching { dwm.DwmSetWindowAttribute(hwnd, attr, on, 4) }.getOrDefault(-1)
        if (hr == 0) break
    }
}
