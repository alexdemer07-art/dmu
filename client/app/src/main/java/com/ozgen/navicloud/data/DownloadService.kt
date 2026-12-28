package com.ozgen.navicloud.data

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
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch
import javax.inject.Inject

/**
 * Загрузки любимого, пока телефон спит.
 *
 * Без этого сервиса очередь качалок — обычный процесс приложения: экран погас →
 * Doze выключает сеть и CPU → «скачалось 9 из 293» и стоп до разблокировки.
 * Foreground-сервис типа `dataSync` держит процесс живым и выводит его из-под
 * фоновых ограничений, а partial wake-lock не даёт уснуть посреди файла.
 *
 * Сервис — только оболочка: очередь и файлы по-прежнему живут в
 * [DownloadRepository]. Он же поднимает и гасит сервис, когда очередь пустеет;
 * `stopSelf` здесь — страховка на случай, если репозиторий этого не сделал.
 */
@AndroidEntryPoint
class DownloadService : Service() {

    @Inject lateinit var downloads: DownloadRepository
    @Inject lateinit var settings: SettingsRepository

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        // Первое уведомление нужно показать сразу: система даёт на это 5 секунд.
        // Язык канала уточнится в первом сборе потока — имя канала можно менять.
        val systemStrings = stringsFor(AppLanguage.SYSTEM)
        createChannel(systemStrings.downloadNotificationChannel, systemStrings.downloadNotificationChannelDesc)
        startForeground(ID, buildNotification(active = null, language = AppLanguage.SYSTEM))
        createWakeLock()

        scope.launch {
            combine(downloads.active, downloads.busy, settings.language) { a, busy, lang ->
                Triple(a, busy, lang)
            }.collect { (active, busy, language) ->
                // Ждём Wi-Fi — качать нечего, и держать процессор бодрым незачем:
                // человек может уйти на мобильном интернете на весь день.
                updateWakeLock(needCpu = busy && active?.waitingForWifi != true)
                if (!busy && active == null) {
                    stopSelf()
                } else {
                    notify(active, language)
                }
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int =
        // Не перезапускать после смерти: очередь всё равно восстанавливается
        // сверкой любимого при запуске приложения.
        START_NOT_STICKY

    override fun onDestroy() {
        scope.cancel()
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        super.onDestroy()
    }

    /** Блокировку создаём заранее: `acquire` из коллектора — без гонки за объектом. */
    private fun createWakeLock() {
        val pm = getSystemService(Context.POWER_SERVICE) as? PowerManager ?: return
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "DMU:downloads").apply {
            setReferenceCounted(false)
        }
    }

    /**
     * Процессор не должен спать между файлами: иначе трек «замирает» на полуслове.
     * Таймаут — страховка от забытой блокировки на большую библиотеку.
     */
    private fun updateWakeLock(needCpu: Boolean) {
        val lock = wakeLock ?: return
        if (needCpu && !lock.isHeld) {
            lock.acquire(60 * 60 * 1000L)
        } else if (!needCpu && lock.isHeld) {
            lock.release()
        }
    }

    private fun createChannel(name: String, description: String) {
        val manager = getSystemService(NotificationManager::class.java) ?: return
        // Существующий канал можно переименовать (важность и звук — нет),
        // поэтому вызов повторяется: язык настроек важнее языка системы.
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, name, NotificationManager.IMPORTANCE_LOW).apply {
                this.description = description
                setShowBadge(false)
                enableVibration(false)
            }
        )
    }

    private fun notify(active: ActiveDownload?, language: AppLanguage) {
        val manager = getSystemService(NotificationManager::class.java) ?: return
        val strings = stringsFor(language)
        createChannel(strings.downloadNotificationChannel, strings.downloadNotificationChannelDesc)
        manager.notify(ID, buildNotification(active, language))
    }

    private fun buildNotification(active: ActiveDownload?, language: AppLanguage): Notification {
        val strings = stringsFor(language)
        val percent = (active?.progress ?: 0f).let { (it * 100).toInt().coerceIn(0, 100) }
        val title = if (active == null) {
            strings.downloadNotificationPreparing
        } else if (active.waitingForWifi) {
            strings.downloadWaitingForWifi(active.title)
        } else {
            strings.downloadInProgress(active.title)
        }
        val text = when {
            active == null -> ""
            active.queued > 1 -> strings.downloadNotificationLeft(active.queued - 1)
            else -> ""
        }
        val open = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

        val builder = NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_download)
            .setContentTitle(title)
            .setContentIntent(open)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setShowWhen(false)
        if (text.isNotEmpty()) builder.setContentText(text)
        if (active != null && !active.waitingForWifi) {
            builder.setProgress(100, percent, false)
        } else {
            builder.setProgress(0, 0, active != null)
        }
        return builder.build()
    }

    companion object {
        private const val CHANNEL_ID = "downloads"
        private const val ID = 4711
    }
}
