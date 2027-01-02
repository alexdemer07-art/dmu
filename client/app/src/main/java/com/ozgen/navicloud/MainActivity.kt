package com.ozgen.navicloud

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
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
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.coroutineScope
import androidx.core.net.toUri
import com.ozgen.navicloud.ui.AppContainer
import com.ozgen.navicloud.ui.LocalAppContainer
import com.ozgen.navicloud.ui.NaviCloudRoot
import com.ozgen.navicloud.ui.components.UpdateBanner
import com.ozgen.navicloud.update.AppUpdater
import com.ozgen.navicloud.ui.screens.servers.ServersScreen
import com.ozgen.navicloud.ui.theme.NaviCloudTheme
import com.ozgen.navicloud.ui.theme.rememberAutoAccent
import dagger.hilt.android.AndroidEntryPoint
import javax.inject.Inject

@AndroidEntryPoint
class MainActivity : ComponentActivity() {

    @Inject lateinit var streamCache: com.ozgen.navicloud.playback.StreamCache
    @Inject lateinit var playerController: PlayerController
    @Inject lateinit var musicRepository: MusicRepository
    @Inject lateinit var serverRepository: ServerRepository
    @Inject lateinit var downloadRepository: DownloadRepository
    @Inject lateinit var settingsRepository: SettingsRepository
    @Inject lateinit var recentSearches: RecentSearchesStore
    @Inject lateinit var audioEffects: com.ozgen.navicloud.audio.AudioEffectsController
    @Inject lateinit var remoteControl: com.ozgen.navicloud.remote.RemoteControlManager
    @Inject lateinit var appUpdater: AppUpdater

    private suspend fun prefetchFirst(id: String) = coroutineScope {
        val cm = getSystemService(android.net.ConnectivityManager::class.java)
        if (!settingsRepository.prefetchEnabled.first() || settingsRepository.offlineMode.first() ||
            (cm?.isActiveNetworkMetered != false && settingsRepository.prefetchWifiOnly.first()) ||
            downloadRepository.localFile(id) != null
        ) return@coroutineScope
        val q = settingsRepository.streamQuality.first()
        val url = musicRepository.streamUrl(id, q.kbps, q.kbps?.let { "mp3" })
        val loader = launch { streamCache.prefetch(url.toUri()) }
        val watcher = launch {
            playerController.state.first { it.isPlaying || it.isBuffering }
            loader.cancel()
        }
        loader.join()
        watcher.cancel()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        // Android 13+ показывает уведомления только с разрешения, а у нас в
        // уведомлении живут плеер и загрузки любимого. Просим один раз: без
        // этого foreground-сервис работает, но человек его не видит.
        requestNotificationPermissionOnce()
        // Проверка обновления на каждом запуске: баннер + уведомление.
        lifecycleScope.launch {
            com.ozgen.navicloud.update.UpdateNotifier.check(
                this@MainActivity, appUpdater, BuildConfig.VERSION_CODE, AppInfo.VERSION,
            )
        }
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
            val updateAvailable by com.ozgen.navicloud.update.UpdateNotifier.available
                .collectAsStateWithLifecycle()
            // Paylaşılan UI'ın bağımlılık kabı — Hilt grafiğinden beslenir
            val container = remember {
                AppContainer(
                    music = musicRepository,
                    player = playerController,
                    servers = serverRepository,
                    downloads = downloadRepository,
                    offline = settingsRepository,
                    waveDj = settingsRepository.waveDj,
                    setWaveDj = settingsRepository::setWaveDj,
                    recents = recentSearches,
                    audioEffects = audioEffects,
                    remoteControl = remoteControl,
                    language = settingsRepository.language,
                    likedDownloadsEnabled = settingsRepository.downloadLiked,
                    welcomeSeen = settingsRepository.welcomeSeen,
                    markWelcomeSeen = settingsRepository::setWelcomeSeen,
                    prefetchWave = { song -> prefetchFirst(song.id) },
                )
            }
            CompositionLocalProvider(
                LocalAppContainer provides container,
            ) {
                NaviCloudTheme(appearance = appearance, autoAccent = autoAccent) {
                    Box(Modifier.fillMaxSize()) {
                        NaviCloudRoot(
                            platformSettings = { nav -> ServersScreen(nav) },
                            // Плашка обновления сверху: баннер «продолжить» не наезжает на неё
                            topBannerInset = if (updateAvailable != null) 80.dp else 0.dp,
                        )
                        // Плашка обновления — поверх всего и под статус-баром.
                        UpdateBanner(
                            updater = appUpdater,
                            modifier = Modifier.align(Alignment.TopCenter).statusBarsPadding(),
                        )
                    }
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleOpenPlayerIntent(intent)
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
