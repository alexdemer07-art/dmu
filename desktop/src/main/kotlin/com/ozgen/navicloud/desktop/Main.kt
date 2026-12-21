package com.ozgen.navicloud.desktop

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toComposeImageBitmap
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.painter.Painter
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Tray
import androidx.compose.ui.window.Window
import androidx.compose.ui.window.application
import androidx.compose.ui.window.rememberWindowState
import coil3.ImageLoader
import coil3.disk.DiskCache
import coil3.disk.directory
import coil3.memory.MemoryCache
import coil3.network.okhttp.OkHttpNetworkFetcherFactory
import coil3.request.crossfade
import com.ozgen.navicloud.data.MusicRepository
import com.ozgen.navicloud.data.AppearancePreferences
import com.ozgen.navicloud.ui.AppContainer
import com.ozgen.navicloud.ui.LocalAppContainer
import com.ozgen.navicloud.ui.NaviCloudRoot
import com.ozgen.navicloud.ui.theme.NaviCloudTheme
import com.ozgen.navicloud.ui.theme.rememberAutoAccent
import com.ozgen.navicloud.remote.rcServerId
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import okhttp3.OkHttpClient
import java.io.File

private class DesktopDeps(
    val container: AppContainer,
    val volume: com.ozgen.navicloud.ui.VolumeController,
    val queueSync: com.ozgen.navicloud.playback.QueueSyncManager,
    val rcManager: com.ozgen.navicloud.remote.RemoteControlManager,
)

/** Uygulama/tepsi ikonu: mor→indigo gradyan yuvarlak kare + beyaz bulut + mor play. */
private val NaviCloudIconPainter: Painter by lazy {
    appImage("navicloud-icon.png")?.let {
        androidx.compose.ui.graphics.painter.BitmapPainter(it.toComposeImageBitmap())
    } ?: androidx.compose.ui.graphics.painter.ColorPainter(Color(0xFFFF8A1E))
}

/**
 * Значок для системного трея: отдельный PNG с полями и прозрачностью. Полноразмерная
 * иконка в 16 px выглядела оранжевым квадратом — в трее её не используем.
 */
private val TrayIconPainter: Painter by lazy {
    appImage("navicloud-tray.png")?.let {
        androidx.compose.ui.graphics.painter.BitmapPainter(it.toComposeImageBitmap())
    } ?: NaviCloudIconPainter
}

/** NaviCloud Desktop: paylaşılan UI + libmpv ses motoru. */
fun main() {
    // Tek örnek: zaten çalışan varsa onu öne getirt ve çık (çift tıkta yeni pencere açma).
    if (!SingleInstance.acquire()) {
        SingleInstance.signalExisting()
        return
    }
    // Saydam (yuvarlak köşeli) mini pencere için: Windows'un varsayılan D3D
    // backend'i saydam pencerede çizilmeyen bölgeyi opak siyah bırakıyordu.
    // OpenGL backend per-pixel alpha'yı doğru temizliyor. renderApi global
    // olduğu için pencere yaratılmadan önce, en başta set edilmeli.
    // Linux'ta skiko default backend (OpenGL/Vulkan) zaten uygun; zorlarsak bazı
    // sürücülerde ilk frame boş çizilip ham AWT arka planı (beyaz) kalıyor.
    if (System.getProperty("os.name").orEmpty().startsWith("Windows")) {
        System.setProperty("skiko.renderApi", "OPENGL")
    }
    // Linux HiDPI köprüsü: çıplak launch'ta (tiling WM/XWayland) sistem ölçeği AWT'ye
    // ulaşmayıp her şey 1x küçük kalabiliyor. Kullanıcı açıkça uiScale vermediyse ve
    // GDK_SCALE (tam sayı) varsa köprüle — AWT init'ten ÖNCE. Kesirli ölçek + kullanıcı
    // override'ı ayrıca Compose LocalDensity ile (Ayarlar → Görünüm).
    if (System.getProperty("sun.java2d.uiScale").isNullOrBlank()) {
        System.getenv("GDK_SCALE")?.trim()?.toDoubleOrNull()?.toInt()?.let { s ->
            if (s in 2..4) System.setProperty("sun.java2d.uiScale", s.toString())
        }
    }
    runApp()
}

private fun runApp() = application {
    val volumeFlow = remember { kotlinx.coroutines.flow.MutableStateFlow(DesktopPrefs.volume / 100f) }
    val deps = remember {
        val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false }
        // Холодная сборка волны/главной может занять десятки секунд: дефолтный
        // readTimeout 10 с обрывал первый запрос («Волна не собралась»), а повтор
        // после прогрева сервера играл мгновенно.
        val okHttp = OkHttpClient.Builder()
            .connectTimeout(15, java.util.concurrent.TimeUnit.SECONDS)
            .readTimeout(60, java.util.concurrent.TimeUnit.SECONDS)
            .writeTimeout(30, java.util.concurrent.TimeUnit.SECONDS)
            // Сервер считает устройство по User-Agent — без этого нативные
            // запросы выглядят как «okhttp» и попадают в «другое».
            .addInterceptor { chain ->
                val request = chain.request()
                if (request.header("User-Agent") == null) {
                    chain.proceed(
                        request.newBuilder()
                            .header(
                                "User-Agent",
                                "DMU/${com.ozgen.navicloud.AppInfo.VERSION} (Windows)",
                            )
                            .build(),
                    )
                } else {
                    chain.proceed(request)
                }
            }
            .build()
        val servers = DesktopServerSource(okHttp, json)
        val offline = DesktopOfflineSource()
        val downloads = DesktopDownloads(servers, okHttp)
        val music = MusicRepository(
            servers,
            InMemoryApiCacheStore(),
            json,
            offline,
            okHttp,
            DesktopLyricsSettings(),
            DesktopWaveGenresSettings(),
        )
        val queueCore = com.ozgen.navicloud.playback.QueueCore(
            music, downloads, offline, FileQueueStateStore(), json,
        )
        // Coil3 tek görsel yükleyici — mini pencere de aynı loader'ı kullanır,
        // o yüzden pencereye değil sürece kur (setSafe: bir kez ayarlar)
        coil3.SingletonImageLoader.setSafe { ctx ->
            ImageLoader.Builder(ctx)
                .components { add(OkHttpNetworkFetcherFactory()) }
                .memoryCache { MemoryCache.Builder().maxSizeBytes(128L * 1024 * 1024).build() }
                .diskCache {
                    DiskCache.Builder()
                        .directory(File(System.getProperty("user.home"), ".navicloud/image_cache"))
                        .maxSizeBytes(250L * 1024 * 1024)
                        .build()
                }
                .crossfade(true)
                .build()
        }
        val engine = MpvEngine().apply { volume = DesktopPrefs.volume }
        val player = MpvPlayerController(
            engine, music, queueCore, DesktopPrefs.streamQualityFlow,
            localFile = { id -> downloads.localPath(id) },
        ).apply { restoreQueue() }
        // Windows medya tuşları + kontrol merkezi/flyout oynatıcısı (SMTC)
        SmtcController(player, okHttp).start()
        // Uzaktan kumanda (RC-1/RC-2): alıcı sunucu + mDNS keşif + lokal↔uzak swap proxy'si.
        // UI container.player olarak ACTIVE'i görür; QueueSync/SMTC LOKAL player'da kalır.
        val rcScope = kotlinx.coroutines.CoroutineScope(
            kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.Default,
        )
        val activePlayer = com.ozgen.navicloud.remote.ActivePlayerController(player, rcScope)
        val selfNameFlow = kotlinx.coroutines.flow.MutableStateFlow(DesktopPrefs.deviceName)
        val rcPairing = FilePairingStore()
        val rcManager = com.ozgen.navicloud.remote.RemoteControlManager(
            local = player,
            active = activePlayer,
            client = com.ozgen.navicloud.remote.OkHttpRcClient(okHttp, json),
            discovery = JmDnsPeerDiscovery(DesktopPrefs.deviceId),
            scope = rcScope,
            // mpv erişimi thread-güvenli → ana thread zorunlu değil
            playerDispatcher = kotlinx.coroutines.Dispatchers.Default,
            selfInfo = {
                com.ozgen.navicloud.remote.RcDeviceInfo(DesktopPrefs.deviceId, selfNameFlow.value, "desktop")
            },
            serverIdFlow = servers.activeServer.map { s -> s?.baseUrl?.let(::rcServerId) },
            artworkResolver = { song -> runCatching { music.coverArtUrl(song.coverArt) }.getOrNull() },
            selfName = selfNameFlow,
            setSelfNameImpl = { name ->
                DesktopPrefs.deviceName = name
                selfNameFlow.value = DesktopPrefs.deviceName
            },
            pairing = rcPairing,
            secret = { DesktopPrefs.remoteSecret.ifBlank { null } },
        )
        val rcServer = com.ozgen.navicloud.remote.RemoteControlServer(
            server = com.ozgen.navicloud.remote.KtorRcServer(json),
            localPlayer = player,
            scope = rcScope,
            playerDispatcher = kotlinx.coroutines.Dispatchers.Default,
            deviceInfo = {
                com.ozgen.navicloud.remote.RcDeviceInfo(DesktopPrefs.deviceId, DesktopPrefs.deviceName, "desktop")
            },
            pairing = rcPairing,
            volumeSink = object : com.ozgen.navicloud.remote.VolumeSink {
                override var volume: Float
                    get() = engine.volume / 100f
                    set(value) {
                        engine.volume = (value * 100).toInt().coerceIn(0, 100)
                        DesktopPrefs.volume = (value * 100).toInt()
                    }
            },
            // Kumanda ederken kilitli (soru turu kararı): meşgulken gelen Hello reddedilir
            isBusy = rcManager::isBusy,
            secret = { DesktopPrefs.remoteSecret.ifBlank { null } },
        )
        // Varsayılan port doluysa OS seçsin; mDNS gerçek boundPort'u yayınlar. Sessiz fail.
        runCatching { rcServer.start(com.ozgen.navicloud.remote.RC_DEFAULT_PORT) }
            .recoverCatching { rcServer.start(0) }
        runCatching { rcManager.start(rcServer.boundPort) }
        // Alıcı göstergesi + PIN gösterimi + "kumandayı al" (RC-3/RC-5)
        rcManager.attachReceiver(rcServer.controllerCount, rcServer.pairPin) { rcServer.kickControllers() }
        // Cihazlar arası kuyruk senkronu — açılışta pull (checkForResume start() içinde tetiklenir),
        // track/pause/periyodik push, kapanışta flushBlocking.
        val queueSync = com.ozgen.navicloud.playback.QueueSyncManager(
            music, servers, offline, FileQueueSyncStateStore(), json,
            kotlinx.coroutines.CoroutineScope(
                kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.Default,
            ),
            player,
            // Masaüstü: mpv erişimi thread-güvenli → ana thread zorunlu değil
            kotlinx.coroutines.Dispatchers.Default,
        ).apply { start() }
        DesktopDeps(
            queueSync = queueSync,
            rcManager = rcManager,
            container = AppContainer(
                music = music,
                player = activePlayer, // UI lokal↔uzak swap proxy'sini görür
                servers = servers,
                downloads = downloads,
                offline = offline,
                recents = InMemoryRecentSearches(),
                queueSync = queueSync,
                remoteControl = rcManager,
                language = DesktopPrefs.languageFlow,
                likedDownloadsEnabled = DesktopPrefs.downloadLikedFlow,
                welcomeSeen = DesktopPrefs.welcomeSeenFlow,
                markWelcomeSeen = { DesktopPrefs.welcomeSeen = true },
                // Ses/EQ efektleri: mpv af zinciri (lokal motora uygulanır)
                audioEffects = DesktopAudioEffects(engine, json),
            ),
            // Ses slider'ı: hedef Remote iken UZAK cihazın sesini sürer (VOLUME cmd), değilse lokal mpv (RC-3)
            volume = object : com.ozgen.navicloud.ui.VolumeController {
                override val state: kotlinx.coroutines.flow.StateFlow<Float> = volumeFlow
                override var volume: Float
                    get() = if (rcManager.isBusy()) rcManager.remoteVolume.value ?: volumeFlow.value
                    else engine.volume / 100f
                    set(value) {
                        val v = value.coerceIn(0f, 1f)
                        if (rcManager.isBusy()) {
                            rcManager.setRemoteVolume(v)
                        } else {
                            engine.volume = (v * 100).toInt()
                            DesktopPrefs.volume = (v * 100).toInt()
                        }
                        volumeFlow.value = v
                    }
            },
        )
    }

    // Главный плеер и мини-окно слушают один поток громкости: слайдеры не расходятся.
    LaunchedEffect(deps) {
        kotlinx.coroutines.coroutineScope {
            launch {
                deps.rcManager.remoteVolume.collect { v ->
                    if (v != null && deps.rcManager.isBusy()) volumeFlow.value = v.coerceIn(0f, 1f)
                }
            }
            launch {
                deps.rcManager.target.collect {
                    volumeFlow.value = deps.volume.volume.coerceIn(0f, 1f)
                }
            }
        }
    }

    val player = deps.container.player
    // Авто-обновление: при запуске фоном проверяем новую версию и ставим её сами.
    // Пользователю ничего нажимать не нужно. Офлайн/сервер недоступен — пропускаем.
    LaunchedEffect(Unit) {
        kotlinx.coroutines.delay(5000)
        try {
            val base = deps.container.servers.activeServer.first()?.baseUrl ?: return@LaunchedEffect
            val dir = DesktopUpdater.installDir() ?: return@LaunchedEffect
            val upd = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                DesktopUpdater.check(base)
            } ?: return@LaunchedEffect
            val ok = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                DesktopUpdater.apply(base, upd, dir)
            }
            if (ok) exitApplication()
        } catch (_: Throwable) {
            // офлайн или сервер недоступен — просто работаем дальше
        }
    }
    val playerState by player.state.collectAsState()
    val language by DesktopPrefs.languageFlow.collectAsState()
    val uiScale by DesktopPrefs.uiScaleFlow.collectAsState()
    val coverTarget by DesktopPrefs.coverTargetFlow.collectAsState()
    val accentColor by DesktopPrefs.accentColorFlow.collectAsState()
    val preferPitchBlack by DesktopPrefs.preferPitchBlackFlow.collectAsState()
    val albumArtGlow by DesktopPrefs.albumArtGlowFlow.collectAsState()
    val appearance = AppearancePreferences(accentColor, preferPitchBlack, albumArtGlow)
    val autoAccent = rememberAutoAccent(
        appearance = appearance,
        artworkUrl = playerState.currentTrack?.artworkUrl,
        cacheKey = playerState.currentTrack?.song?.coverArt,
    )
    val strings = com.ozgen.navicloud.i18n.stringsFor(language)
    var windowVisible by remember { mutableStateOf(true) }
    var miniOpen by remember { mutableStateOf(false) }
    // Трей-меню рисуем сами: системный Win32-popup не подчиняется теме.
    var trayMenuAt by remember { mutableStateOf<java.awt.Point?>(null) }
    // Значок трея живёт на этом уровне: он нужен и в onCloseRequest (подсказка
    // «свёрнуто в трей»), а не только внутри эффекта его создания.
    var trayIcon by remember { mutableStateOf<java.awt.TrayIcon?>(null) }
    var trayHintShown by remember { mutableStateOf(false) }
    // Mini pencere durumu (konum + varyant) tek kaynaktan — motordan bağımsız
    val miniModel = remember { MiniWindowModel() }
    val savedWindowBounds = remember { DesktopPrefs.mainWindowBounds }
    val windowState = rememberWindowState(
        size = savedWindowBounds?.let { DpSize(it.width.dp, it.height.dp) } ?: DpSize(1280.dp, 800.dp),
        position = savedWindowBounds?.let {
            androidx.compose.ui.window.WindowPosition.Absolute(it.x.dp, it.y.dp)
        } ?: androidx.compose.ui.window.WindowPosition.PlatformDefault,
    )
    // Ana pencere AWT referansı (tek-instance "öne getir" için) — Window içeriğinde set edilir.
    var windowRef by remember { mutableStateOf<androidx.compose.ui.awt.ComposeWindow?>(null) }

    fun showWindow() {
        miniOpen = false
        windowState.isMinimized = false
        windowVisible = true
    }

    // Tek-instance: ikinci kez açılış sinyali gelince mevcut pencereyi öne getir (tepside/minimize'da bile).
    val focusReq by SingleInstance.focusRequests.collectAsState()
    LaunchedEffect(focusReq) {
        if (focusReq > 0) {
            showWindow()
            windowRef?.let { runCatching { it.toFront(); it.requestFocus() } }
        }
    }

    fun openMini() {
        miniOpen = true
        windowVisible = false
    }

    fun quitApp() {
        deps.queueSync.flushBlocking(1500)
        deps.rcManager.stop() // mDNS goodbye — diğer cihazların listesinden düş
        exitApplication()
    }

    // Linux: AWT tepsisi KDE/GNOME'da işlevsiz (XEmbed) — D-Bus StatusNotifierItem dene.
    // Callback'ler dbus thread'inden gelir; Compose state'ine AWT EDT üzerinden dokun.
    val linuxTray = remember {
        fun ui(block: () -> Unit): () -> Unit = { javax.swing.SwingUtilities.invokeLater(block) }
        LinuxTray(
            onShow = ui { showWindow() },
            onMini = ui { openMini() },
            onPlayPause = { deps.container.player.togglePlayPause() },
            onPrev = { deps.container.player.skipPrevious() },
            onNext = { deps.container.player.skipNext() },
            onQuit = ui { quitApp() },
        ).takeIf { it.start() }
    }
    // Linux medya tuşları + KDE/GNOME medya denetçisi (SMTC'nin muadili).
    // UI gibi ACTIVE player'ı sürer; ses de ana ses slider'ıyla aynı yoldan (RC'de uzak cihaz).
    remember {
        fun ui(block: () -> Unit): () -> Unit = { javax.swing.SwingUtilities.invokeLater(block) }
        MprisController(
            player = deps.container.player,
            onRaise = ui { showWindow() },
            onQuit = ui { quitApp() },
            getVolume = { deps.volume.volume },
            setVolume = { deps.volume.volume = it },
        ).apply { start() }
    }
    if (linuxTray != null) {
        LaunchedEffect(playerState.currentTrack, playerState.isPlaying) {
            linuxTray.update(
                tooltip = playerState.currentTrack?.let { "${it.song.artist} — ${it.song.title}" } ?: "",
                playLabel = if (playerState.isPlaying) strings.commonPause else strings.commonPlay,
                hasTrack = playerState.currentTrack != null,
            )
        }
    } else {
        // Свой AWT-трей, а не Compose `Tray`: он умеет только левый клик, а
        // системное меню правой кнопки перекрасить нельзя. Здесь оба клика
        // открывают наше меню в теме приложения, значок — отдельный трей-PNG
        // (полноразмерная иконка в 16 px выглядела оранжевым квадратом).
        DisposableEffect(Unit) {
            val supported = java.awt.SystemTray.isSupported()
            val source = appImage("navicloud-tray.png")
            if (!supported || source == null) {
                // Молча не пропускаем: раньше именно этот путь и оставлял приложение
                // без значка вообще (classpath-путь со слэшем не находился).
                System.err.println("DMU tray: supported=$supported icon=${source != null}")
                onDispose { }
            } else {
                val systemTray = java.awt.SystemTray.getSystemTray()
                val traySize = systemTray.trayIconSize
                val side = traySize?.width?.takeIf { it > 0 } ?: 16
                val icon = java.awt.TrayIcon(scaleIcon(source, side), "DMU")
                icon.isImageAutoSize = true
                icon.addMouseListener(
                    object : java.awt.event.MouseAdapter() {
                        override fun mouseReleased(event: java.awt.event.MouseEvent) {
                            // Правая кнопка на Windows приходит как release с popup-trigger,
                            // на некоторых тулках — как BUTTON3. Левый клик тоже открывает
                            // меню: это единственный способ добраться до «Выход» из трея.
                            if (event.isPopupTrigger ||
                                event.button == java.awt.event.MouseEvent.BUTTON3 ||
                                event.button == java.awt.event.MouseEvent.BUTTON1
                            ) {
                                trayMenuAt = java.awt.Point(event.xOnScreen, event.yOnScreen)
                            }
                        }
                    },
                )
                runCatching { systemTray.add(icon) }
                    .onFailure { System.err.println("DMU tray: add failed: $it") }
                trayIcon = icon
                onDispose {
                    runCatching { systemTray.remove(icon) }
                    trayIcon = null
                }
            }
        }
        // Подсказку трея обновлять нельзя без хаков: у java.awt.TrayIcon Kotlin
        // мапит tooltip в приватное поле. Оставляем статичную «DMU» — клики важнее.
    }

    trayMenuAt?.let { point ->
        TrayMenuWindow(
            anchorX = point.x,
            anchorY = point.y,
            appearance = appearance,
            autoAccent = autoAccent,
            isPlaying = playerState.isPlaying,
            hasTrack = playerState.currentTrack != null,
            onShow = { trayMenuAt = null; showWindow() },
            onMini = { trayMenuAt = null; openMini() },
            onPlayPause = { trayMenuAt = null; player.togglePlayPause() },
            onPrevious = { trayMenuAt = null; player.skipPrevious() },
            onNext = { trayMenuAt = null; player.skipNext() },
            onExit = { trayMenuAt = null; quitApp() },
            onDismiss = { trayMenuAt = null },
        )
    }

    Window(
        onCloseRequest = {
            // Kapanış/küçültmede güncel kuyruğu sunucuya it (timeout'lu, asılmaz)
            deps.queueSync.flushBlocking(1500)
            // Ayar açıksa pencereyi tepsiye küçült (advertise SÜRER — hâlâ kumanda edilebilir);
            // kapalıysa mDNS goodbye + tam çıkış
            if (DesktopPrefs.closeToTray) {
                windowVisible = false
                // Windows 11 держит новые значки в переполнении трея («^»). Без
                // подсказки окно просто исчезает, и его ищут по всей панели.
                if (!trayHintShown) {
                    trayIcon?.let { icon ->
                        trayHintShown = true
                        runCatching {
                            icon.displayMessage(
                                com.ozgen.navicloud.AppInfo.NAME,
                                strings.trayHiddenHint,
                                java.awt.TrayIcon.MessageType.INFO,
                            )
                        }
                    }
                }
            } else {
                deps.rcManager.stop()
                exitApplication()
            }
        },
        visible = windowVisible,
        state = windowState,
        title = "DMU",
        icon = NaviCloudIconPainter,
    ) {
        // Pencere AWT referansını tek-instance "öne getir" için dışarı ver
        androidx.compose.runtime.SideEffect { windowRef = window }
        // Windows: тёмная шапка окна вместо белой полосы ОС над тёмным UI.
        LaunchedEffect(Unit) {
            repeat(25) {
                if (window.isDisplayable) {
                    runCatching { applyDarkTitleBar(window) }
                    return@LaunchedEffect
                }
                kotlinx.coroutines.delay(100)
            }
        }
        // Минимальный размер окна: иначе PlayerSheet на маленькой высоте
        // обрезает контролы (а совсем крошечное окно может уронить раскладку).
        LaunchedEffect(window) {
            runCatching { window.minimumSize = java.awt.Dimension(800, 560) }
            repeat(25) {
                if (window.isDisplayable) {
                    val rect = java.awt.Rectangle(window.x, window.y, window.width, window.height)
                    val wa = MiniGeometry.workArea(MiniGeometry.screenForRect(rect))
                    val target = MiniGeometry.clampToWorkArea(rect.x, rect.y, rect.width, rect.height, wa)
                    if (target.x != window.x || target.y != window.y) {
                        runCatching { window.setLocation(target.x, target.y) }
                    }
                    return@LaunchedEffect
                }
                kotlinx.coroutines.delay(100)
            }
        }
        // Запоминаем размер/позицию главного окна (dp), чтобы следующий запуск
        // открывался там же. Пишем только когда реально что-то изменилось.
        val mainWindowDensity = androidx.compose.ui.platform.LocalDensity.current.density
        LaunchedEffect(window) {
            var last = ""
            while (true) {
                kotlinx.coroutines.delay(1000)
                val w = window.width
                val h = window.height
                if (w > 0 && h > 0 && mainWindowDensity > 0f) {
                    val bounds = MainWindowBounds(
                        x = window.x / mainWindowDensity,
                        y = window.y / mainWindowDensity,
                        width = w / mainWindowDensity,
                        height = h / mainWindowDensity,
                    )
                    val key = "${bounds.x},${bounds.y},${bounds.width},${bounds.height}"
                    if (key != last) {
                        last = key
                        DesktopPrefs.mainWindowBounds = bounds
                    }
                }
            }
        }
        // Gizliyken tekrar gösterilince öne getir (tepsiden dönüş) + başka cihazın
        // bıraktığı kuyruğu yeniden yokla (açıkken de sync yakalasın)
        LaunchedEffect(windowVisible) {
            if (windowVisible) {
                runCatching { window.toFront() }
                deps.queueSync.requestResumeCheck()
            }
        }
        CompositionLocalProvider(
            LocalAppContainer provides deps.container,
            com.ozgen.navicloud.ui.LocalVolumeController provides deps.volume,
            com.ozgen.navicloud.ui.LocalMiniPlayerToggle provides { openMini() },
        ) {
            // Masaüstü UI ölçeği: sistem density'yi kullanıcı çarpanıyla override et
            // (dp+sp birlikte, Skiko yeniden çizer → keskin). 1f = Otomatik (sisteme uy).
            val base0 = androidx.compose.ui.platform.LocalDensity.current
            androidx.compose.runtime.CompositionLocalProvider(
                androidx.compose.ui.platform.LocalDensity provides
                    androidx.compose.ui.unit.Density(base0.density * uiScale, base0.fontScale),
                com.ozgen.navicloud.ui.components.LocalCoverTarget provides coverTarget.dp,
            ) {
                NaviCloudTheme(appearance = appearance, autoAccent = autoAccent) {
                    NaviCloudRoot(
                        platformSettings = { nav -> DesktopSettingsScreen(nav) },
                    )
                    // hi-DPI ilk-açılış ipucu: yüksek çözünürlük ekran ama düşük density
                    // (sistem ölçeği alınmamış → her şey küçük) algılanırsa tek-seferlik,
                    // kapatılabilir hatırlatma — kullanıcıyı Görünüm ölçeğine yönlendirir.
                    var hiDpiHint by remember { mutableStateOf(false) }
                    LaunchedEffect(Unit) {
                        if (!DesktopPrefs.hiDpiHintShown) {
                            val physW = runCatching {
                                java.awt.GraphicsEnvironment.getLocalGraphicsEnvironment()
                                    .defaultScreenDevice.displayMode.width
                            }.getOrDefault(0)
                            if (physW >= 2800 && base0.density < 1.25f) hiDpiHint = true
                        }
                    }
                    if (hiDpiHint) {
                        androidx.compose.material3.AlertDialog(
                            onDismissRequest = { hiDpiHint = false; DesktopPrefs.hiDpiHintShown = true },
                            title = { androidx.compose.material3.Text(strings.hiDpiHintTitle) },
                            text = { androidx.compose.material3.Text(strings.hiDpiHintBody) },
                            confirmButton = {
                                androidx.compose.material3.TextButton(onClick = {
                                    hiDpiHint = false; DesktopPrefs.hiDpiHintShown = true
                                }) { androidx.compose.material3.Text(strings.commonClose) }
                            },
                        )
                    }
                }
            }
        }
    }

    // Her zaman üstte kalabilen mini oynatıcı (ayrı, çerçevesiz pencere).
    // Varyant modelde tutulur; değişince pencere aynı konumda swap olur.
    if (miniOpen) {
        when (miniModel.variant) {
            MiniVariant.STANDARD -> MiniPlayerWindow(
                player,
                miniModel,
                appearance,
                autoAccent,
                container = deps.container,
                volume = deps.volume,
                onExpand = { showWindow() },
            )
            MiniVariant.VINYL -> MiniVinylWindow(
                player,
                miniModel,
                appearance,
                autoAccent,
                onExpand = { showWindow() },
            )
        }
    }
}
