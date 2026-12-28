package com.ozgen.navicloud.update

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import com.ozgen.navicloud.MainActivity
import com.ozgen.navicloud.R
import com.ozgen.navicloud.i18n.AppLanguage
import com.ozgen.navicloud.i18n.stringsFor
import dagger.hilt.android.AndroidEntryPoint
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import javax.inject.Inject

/**
 * Скачивание обновления приложения в фоне.
 *
 * Без сервиса загрузка APK жила в корутине экрана настроек: погас экран —
 * Android заморозил процесс, и обновление «сбрасывалось». Foreground-сервис
 * типа `dataSync` держит процесс живым и выводит его из-под фоновых
 * ограничений, а wake-lock не даёт уснуть посреди файла.
 *
 * Сервис — тонкая оболочка: файл, прогресс и проверку sha256 делает
 * [UpdateDownloads], очередь треков живёт в своём сервисе отдельно.
 */
@AndroidEntryPoint
class UpdateService : Service() {

    @Inject lateinit var downloads: UpdateDownloads

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createChannel()
        val pm = getSystemService(Context.POWER_SERVICE) as? PowerManager
        wakeLock = pm?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "DMU:update")?.apply {
            setReferenceCounted(false)
            acquire(30 * 60 * 1000L)
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val url = intent?.getStringExtra(EXTRA_URL)
        val sha = intent?.getStringExtra(EXTRA_SHA).orEmpty()
        val version = intent?.getStringExtra(EXTRA_VERSION).orEmpty()
        if (url.isNullOrBlank()) {
            stopSelf()
            return START_NOT_STICKY
        }

        startForeground(ID, notification(version, 0, done = false))
        downloads.markDownloading(0)

        scope.launch {
            runCatching {
                downloads.fetch(url, sha) { percent ->
                    downloads.markDownloading(percent)
                    notify(notification(version, percent, done = false))
                }
            }.onSuccess {
                downloads.markReady()
                notify(notification(version, 100, done = true))
            }.onFailure { error ->
                val reason = error.message ?: error.javaClass.simpleName
                downloads.markFailed(reason)
                notify(failureNotification(version))
            }
            stopForeground(STOP_FOREGROUND_DETACH)
            stopSelf()
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        scope.cancel()
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
        super.onDestroy()
    }

    private fun notify(notification: Notification) {
        getSystemService(NotificationManager::class.java)?.notify(ID, notification)
    }

    private fun createChannel() {
        val strings = stringsFor(AppLanguage.SYSTEM)
        getSystemService(NotificationManager::class.java)?.createNotificationChannel(
            NotificationChannel(
                CHANNEL_ID,
                strings.updateChannel,
                NotificationManager.IMPORTANCE_LOW,
            ).apply {
                description = strings.updateChannelDesc
                setShowBadge(false)
                enableVibration(false)
            }
        )
    }

    private fun notification(version: String, percent: Int, done: Boolean): Notification {
        val strings = stringsFor(AppLanguage.SYSTEM)
        val open = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val name = version.ifBlank { strings.settingsUpdateLatest }
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_download)
            .setContentTitle(
                if (done) strings.updateNotifReady(name) else strings.updateNotifDownloading(name, percent)
            )
            .setContentIntent(open)
            .setOngoing(!done)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setShowWhen(false)
            .setProgress(100, percent, false)
            .build()
    }

    private fun failureNotification(version: String): Notification {
        val strings = stringsFor(AppLanguage.SYSTEM)
        val open = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_download)
            .setContentTitle(strings.updateNotifFailed)
            .setContentText(version.ifBlank { null })
            .setContentIntent(open)
            .setAutoCancel(true)
            .setSilent(true)
            .build()
    }

    companion object {
        private const val CHANNEL_ID = "updates"
        private const val ID = 4712
        private const val EXTRA_URL = "url"
        private const val EXTRA_SHA = "sha"
        private const val EXTRA_VERSION = "version"

        /** Запуск скачивания из интерфейса: сервис сам всё доделает и в фоне. */
        fun start(context: Context, url: String, sha256: String, version: String) {
            val intent = Intent(context, UpdateService::class.java).apply {
                putExtra(EXTRA_URL, url)
                putExtra(EXTRA_SHA, sha256)
                putExtra(EXTRA_VERSION, version)
            }
            androidx.core.content.ContextCompat.startForegroundService(context, intent)
        }
    }
}
