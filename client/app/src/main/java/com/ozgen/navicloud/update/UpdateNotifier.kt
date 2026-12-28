package com.ozgen.navicloud.update

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import com.ozgen.navicloud.MainActivity
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/**
 * Проверка обновления на старте: баннер в приложении + системное уведомление.
 *
 * Раньше версия проверялась только при открытии «Настроек», поэтому человек
 * жил на старой сборке неделями. Теперь проверка идёт при каждом запуске
 * приложения; уведомление появляется, если система разрешает
 * `POST_NOTIFICATIONS`, а баннер — всегда, без разрешений.
 */
object UpdateNotifier {

    private const val CHANNEL_ID = "updates"
    private const val NOTIFICATION_ID = 4101
    private const val PREFS = "dmu_update"
    private const val PREF_LAST_NOTIFIED_CODE = "last_notified_code"

    private val _available = MutableStateFlow<AppUpdater.Remote?>(null)

    /** Найденное обновление для баннера в UI; `null` — показывать нечего. */
    val available: StateFlow<AppUpdater.Remote?> = _available

    fun dismiss() {
        _available.value = null
    }

    /** Один запрос на запуск приложения. Ошибки сети здесь молчаливые. */
    suspend fun check(context: Context, updater: AppUpdater, currentCode: Int, currentName: String) {
        val result = runCatching { updater.check(currentCode, currentName) }.getOrNull() ?: return
        if (result !is AppUpdater.Check.Available) {
            _available.value = null
            return
        }
        _available.value = result.remote
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val lastNotified = prefs.getInt(PREF_LAST_NOTIFIED_CODE, 0)
        // Один пуш на версию: периодическая проверка и запуск приложения не
        // должны напоминать об одном и том же обновлении каждый раз.
        if (result.remote.versionCode <= lastNotified) return
        if (notify(context, result.remote)) {
            prefs.edit().putInt(PREF_LAST_NOTIFIED_CODE, result.remote.versionCode).apply()
        }
    }

    private fun notify(context: Context, remote: AppUpdater.Remote): Boolean {
        // Android 13+: без разрешения уведомление просто не показываем — баннер
        // в приложении остаётся, так что человек всё равно узнает.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            return false
        }
        ensureChannel(context)
        val open = PendingIntent.getActivity(
            context,
            0,
            Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val s = com.ozgen.navicloud.i18n.I18n.strings
        val notification = Notification.Builder(context, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.stat_sys_download)
            .setContentTitle(s.settingsUpdateAvailable(remote.versionName))
            .setContentText(s.settingsUpdateAvailableDesc)
            .setAutoCancel(true)
            .setContentIntent(open)
            .build()
        context.getSystemService(NotificationManager::class.java)?.notify(NOTIFICATION_ID, notification)
        return true
    }

    private fun ensureChannel(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        if (manager.getNotificationChannel(CHANNEL_ID) != null) return
        val s = com.ozgen.navicloud.i18n.I18n.strings
        manager.createNotificationChannel(
            NotificationChannel(
                CHANNEL_ID,
                s.updateChannel,
                NotificationManager.IMPORTANCE_DEFAULT,
            ).apply { description = s.updateChannelDesc },
        )
    }
}
