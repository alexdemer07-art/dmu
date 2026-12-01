package com.ozgen.navicloud

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.ozgen.navicloud.data.DownloadRepository
import com.ozgen.navicloud.data.MusicRepository
import com.ozgen.navicloud.data.RecentSearchesStore
import com.ozgen.navicloud.data.ServerRepository
import com.ozgen.navicloud.data.SettingsRepository
import com.ozgen.navicloud.data.AppearancePreferences
import androidx.lifecycle.lifecycleScope
import com.ozgen.navicloud.playback.PlaybackService
import com.ozgen.navicloud.playback.PlayerController
import com.ozgen.navicloud.playback.QueueSyncManager
import kotlinx.coroutines.launch
import com.ozgen.navicloud.ui.AppContainer
import com.ozgen.navicloud.ui.LocalAppContainer
import com.ozgen.navicloud.ui.NaviCloudRoot
import com.ozgen.navicloud.ui.screens.servers.ServersScreen
import com.ozgen.navicloud.ui.theme.NaviCloudTheme
import com.ozgen.navicloud.ui.theme.rememberAutoAccent
import dagger.hilt.android.AndroidEntryPoint
import javax.inject.Inject

@AndroidEntryPoint
class MainActivity : ComponentActivity() {

    @Inject lateinit var playerController: PlayerController
    @Inject lateinit var musicRepository: MusicRepository
    @Inject lateinit var serverRepository: ServerRepository
    @Inject lateinit var downloadRepository: DownloadRepository
    @Inject lateinit var settingsRepository: SettingsRepository
    @Inject lateinit var recentSearches: RecentSearchesStore
    @Inject lateinit var audioEffects: com.ozgen.navicloud.audio.AudioEffectsController
    @Inject lateinit var queueSync: QueueSyncManager
    @Inject lateinit var remoteControl: com.ozgen.navicloud.remote.RemoteControlManager

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        // Android 13+ показывает уведомления только с разрешения, а у нас в
        // уведомлении живут плеер и загрузки любимого. Просим один раз: без
        // этого foreground-сервис работает, но человек его не видит.
        requestNotificationPermissionOnce()
        queueSync.start()
        handleOpenPlayerIntent(intent)
        setContent {
            val appearance by settingsRepository.appearance.collectAsStateWithLifecycle(
                initialValue = AppearancePreferences(),
            )
            val playerState by playerController.state.collectAsStateWithLifecycle()
            val autoAccent = rememberAutoAccent(
                appearance = appearance,
                artworkUrl = playerState.currentTrack?.artworkUrl,
                cacheKey = playerState.currentTrack?.song?.coverArt,
            )
            // Paylaşılan UI'ın bağımlılık kabı — Hilt grafiğinden beslenir
            val container = remember {
                AppContainer(
                    music = musicRepository,
                    player = playerController,
                    servers = serverRepository,
                    downloads = downloadRepository,
                    offline = settingsRepository,
                    recents = recentSearches,
                    audioEffects = audioEffects,
                    queueSync = queueSync,
                    remoteControl = remoteControl,
                    language = settingsRepository.language,
                )
            }
            CompositionLocalProvider(
                LocalAppContainer provides container,
            ) {
                NaviCloudTheme(appearance = appearance, autoAccent = autoAccent) {
                    NaviCloudRoot(
                        platformSettings = { nav -> ServersScreen(nav) },
                    )
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleOpenPlayerIntent(intent)
    }

    // Ön plana gelince başka cihazın bıraktığı kuyruğu yokla; arka plana/kapanışa geçerken
    // güncel durumu sunucuya it (throttle bypass). İkisi de sessiz fail.
    override fun onStart() {
        super.onStart()
        queueSync.requestResumeCheck()
    }

    override fun onStop() {
        super.onStop()
        lifecycleScope.launch { queueSync.flush() }
    }

    private fun handleOpenPlayerIntent(intent: Intent?) {
        if (intent?.action == PlaybackService.ACTION_OPEN_PLAYER) {
            playerController.requestExpand()
        }
    }

    /** Разрешение на уведомления (Android 13+): просим один раз, отказ не ломает приложение. */
    private fun requestNotificationPermissionOnce() {
        if (android.os.Build.VERSION.SDK_INT < 33) return
        val permission = android.Manifest.permission.POST_NOTIFICATIONS
        if (checkSelfPermission(permission) == android.content.pm.PackageManager.PERMISSION_GRANTED) return
        if (shouldShowRequestPermissionRationale(permission)) return
        requestPermissions(arrayOf(permission), REQUEST_NOTIFICATIONS)
    }

    private companion object {
        private const val REQUEST_NOTIFICATIONS = 4021
    }
}
