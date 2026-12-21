package com.ozgen.navicloud.ui.components

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.ozgen.navicloud.update.AppUpdater
import com.ozgen.navicloud.update.UpdateNotifier
import com.ozgen.navicloud.update.UpdateService
import kotlinx.coroutines.launch

/**
 * Плашка «доступно обновление» поверх приложения.
 *
 * Показывается, когда стартовая проверка нашла новую сборку. Тап по «Обновить»
 * качает APK сервисом (экран может погаснуть) и отдаёт системному установщику;
 * без разрешения на установку сначала открывается его экран.
 */
@Composable
fun UpdateBanner(updater: AppUpdater, modifier: Modifier = Modifier) {
    val remote by UpdateNotifier.available.collectAsStateWithLifecycle()
    val current = remote ?: return
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val language by com.ozgen.navicloud.ui.LocalAppContainer.current.language
        .collectAsStateWithLifecycle(initialValue = com.ozgen.navicloud.i18n.I18n.language)
    val strings = com.ozgen.navicloud.i18n.stringsFor(language)

    Surface(
        modifier = modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
        shape = RoundedCornerShape(14.dp),
        color = MaterialTheme.colorScheme.primaryContainer,
        tonalElevation = 2.dp,
    ) {
        Row(
            modifier = Modifier.padding(start = 14.dp, end = 4.dp, top = 10.dp, bottom = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Column(Modifier.weight(1f)) {
                Text(
                    strings.settingsUpdateAvailable(current.versionName),
                    style = MaterialTheme.typography.titleSmall,
                    color = MaterialTheme.colorScheme.onPrimaryContainer,
                )
                Text(
                    strings.updateBannerBody,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onPrimaryContainer,
                )
            }
            TextButton(
                onClick = {
                    if (!updater.canInstall()) {
                        runCatching { context.startActivity(updater.installPermissionIntent()) }
                        return@TextButton
                    }
                    scope.launch {
                        val url = updater.absoluteUrl(current) ?: return@launch
                        UpdateService.start(context, url, current.sha256, current.versionName)
                        UpdateNotifier.dismiss()
                    }
                },
            ) {
                Text(strings.updateBannerAction)
            }
            IconButton(onClick = { UpdateNotifier.dismiss() }) {
                Icon(
                    Icons.Rounded.Close,
                    contentDescription = strings.commonClose,
                    tint = MaterialTheme.colorScheme.onPrimaryContainer,
                )
            }
        }
    }
}
