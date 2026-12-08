package com.ozgen.navicloud.desktop

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Window
import androidx.compose.ui.window.WindowPosition
import androidx.compose.ui.window.rememberWindowState
import com.ozgen.navicloud.data.AppearancePreferences
import com.ozgen.navicloud.i18n.I18n
import com.ozgen.navicloud.ui.theme.NaviCloudTheme
import java.awt.GraphicsEnvironment
import java.awt.Rectangle
import java.awt.Window as AwtWindow
import java.awt.event.WindowAdapter
import java.awt.event.WindowEvent

/**
 * Меню в трее в стиле приложения.
 *
 * Штатное меню Compose `Tray` на Windows — это системный Win32-popup: светлый,
 * с чужим шрифтом, без темы. Перекрасить его нельзя, поэтому пункты рисуем сами:
 * безрамочное прозрачное окно у курсора, закрывается по потере фокуса.
 */
@Composable
fun TrayMenuWindow(
    anchorX: Int,
    anchorY: Int,
    appearance: AppearancePreferences,
    autoAccent: Color?,
    isPlaying: Boolean,
    hasTrack: Boolean,
    onShow: () -> Unit,
    onMini: () -> Unit,
    onPlayPause: () -> Unit,
    onPrevious: () -> Unit,
    onNext: () -> Unit,
    onExit: () -> Unit,
    onDismiss: () -> Unit,
) {
    val size = DpSize(232.dp, 336.dp)
    val state = rememberWindowState(size = size, position = WindowPosition(0.dp, 0.dp))
    val strings = I18n.strings
    val widthPx = with(LocalDensity.current) { 232.dp.toPx().toInt() }
    val heightPx = with(LocalDensity.current) { 336.dp.toPx().toInt() }

    Window(
        onCloseRequest = onDismiss,
        state = state,
        undecorated = true,
        transparent = true,
        resizable = false,
        alwaysOnTop = true,
        title = "DMU",
    ) {
        val win = window
        // Позиция в пикселях, а не в dp: меню должно встать ровно у курсора и не
        // уехать за край экрана при масштабировании Windows.
        LaunchedEffect(win) { placeNearTray(win, anchorX, anchorY, widthPx, heightPx) }
        DisposableEffect(win) {
            val listener = object : WindowAdapter() {
                override fun windowLostFocus(event: WindowEvent) = onDismiss()
            }
            win.addWindowFocusListener(listener)
            onDispose { win.removeWindowFocusListener(listener) }
        }

        NaviCloudTheme(appearance = appearance, autoAccent = autoAccent) {
            Surface(
                modifier = Modifier.fillMaxSize().clip(RoundedCornerShape(12.dp)),
                color = MaterialTheme.colorScheme.surface,
                tonalElevation = 3.dp,
            ) {
                Column(Modifier.fillMaxSize().padding(vertical = 6.dp)) {
                    TrayMenuItem(strings.trayShow, onClick = onShow)
                    TrayMenuItem(strings.playerMiniPlayer, onClick = onMini)
                    HorizontalDivider(
                        Modifier.padding(vertical = 4.dp),
                        color = MaterialTheme.colorScheme.outlineVariant,
                    )
                    TrayMenuItem(
                        if (isPlaying) strings.commonPause else strings.commonPlay,
                        enabled = hasTrack,
                        onClick = onPlayPause,
                    )
                    TrayMenuItem(strings.commonPrevious, enabled = hasTrack, onClick = onPrevious)
                    TrayMenuItem(strings.commonNext, enabled = hasTrack, onClick = onNext)
                    HorizontalDivider(
                        Modifier.padding(vertical = 4.dp),
                        color = MaterialTheme.colorScheme.outlineVariant,
                    )
                    TrayMenuItem(strings.trayExit, onClick = onExit)
                }
            }
        }
    }
}

@Composable
private fun TrayMenuItem(label: String, enabled: Boolean = true, onClick: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(enabled = enabled) { onClick() }
            .padding(horizontal = 16.dp, vertical = 11.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            label,
            style = MaterialTheme.typography.bodyMedium,
            color = if (enabled) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** Ставит меню над курсором и зажимает в границы того монитора, где кликнули. */
private fun placeNearTray(win: AwtWindow, anchorX: Int, anchorY: Int, widthPx: Int, heightPx: Int) {
    val screen: Rectangle = GraphicsEnvironment.getLocalGraphicsEnvironment()
        .screenDevices
        .firstOrNull { it.defaultConfiguration.bounds.contains(anchorX, anchorY) }
        ?.defaultConfiguration?.bounds
        ?: GraphicsEnvironment.getLocalGraphicsEnvironment().maximumWindowBounds

    val x = (anchorX - widthPx + 8).coerceIn(screen.x, screen.x + screen.width - widthPx)
    val y = (anchorY - heightPx - 8).coerceIn(screen.y, screen.y + screen.height - heightPx)
    win.setLocation(x, y)
}
