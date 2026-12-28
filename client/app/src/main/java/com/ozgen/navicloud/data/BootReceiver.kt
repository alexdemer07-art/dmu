package com.ozgen.navicloud.data

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import dagger.hilt.android.AndroidEntryPoint
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import javax.inject.Inject

/**
 * Досверка любимого после перезагрузки телефона.
 *
 * Очередь загрузок живёт в памяти: ребут её обнуляет, а сверка при запуске
 * приложения срабатывает только когда человек сам откроет DMU. При включённой
 * галочке «Скачивать лайкнутые» тянем starred с сервера и ставим недостающее
 * в очередь сразу после BOOT_COMPLETED. Без сети/сервера — тихо ничего не делаем:
 * при следующем запуске приложения сверка всё равно повторится.
 */
@AndroidEntryPoint
class BootReceiver : BroadcastReceiver() {

    @Inject lateinit var settings: SettingsRepository
    @Inject lateinit var music: MusicRepository
    @Inject lateinit var downloads: DownloadRepository

    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED) return
        val pending = goAsync()
        CoroutineScope(SupervisorJob() + Dispatchers.IO).launch {
            try {
                if (!settings.downloadLiked.first()) return@launch
                val starred = runCatching { music.starred(force = true).songs }
                    .getOrNull()
                    .orEmpty()
                if (starred.isNotEmpty()) downloads.enqueue(starred)
            } finally {
                pending.finish()
            }
        }
    }
}
