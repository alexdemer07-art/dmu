# Android: раздача через foreground-сервис

> **АРХИВ (2026-12-20, обновлено 2026-12-21).** Спецификация писалась под форк Tempus;
> актуальный Android-клиент — KMP-приложение в `client/` (Android + Windows). **P2P-раздача
> с устройств удалена из продукта 2026-12-21 (решение Demer, миграция БД v14): протокол
> `/api/rtc/*` и foreground-сервис раздачи больше не реализуются.** Ниже — историческая
> справка.

Проекта Tempus в этом репозитории нет (форк живёт отдельно). Здесь — спецификация
и скелет кода, которые переносятся в форк без изменения протокола.

## Что уже собирается: WebView-обёртка (`wrapper/`)

Тонкое приложение «иконка на домашнем экране + полноэкранно»: один `WebView`,
загружающий `https://music.demerdxbx.ru`. Собирается **без Gradle и Android Studio** —
только SDK: `aapt2` → `javac` → `d8` → `zipalign` → `apksigner`.

```powershell
pwsh -File android\wrapper\build.ps1      # → android\wrapper\build\dmu.apk
adb install -r android\wrapper\build\dmu.apk
```

Что внутри: `INTERNET`, cookie-сессия (`CookieManager`, `flush` в `onPause`),
разрешение звука без жеста (`setMediaPlaybackRequiresUserGesture(false)`), «назад» —
по истории сайта. `allowBackup=false`: cookie не уезжает в бэкапы.

**Пароля в APK нет и не будет.** APK — это zip: строку из него достанет любая утилита.
Вход выполняется один раз руками, дальше приложение носит cookie. Ключ подписи лежит
вне репозитория (`%LOCALAPPDATA%\Dmu\dmu.jks`): пересборка другим ключом не встанет
поверх установленного приложения.

Ограничение честно: WebView не даёт настоящего фонового сервиса, поэтому воспроизведение
при выключенном экране может паузиться. Для фона и локскрина лучше PWA из Chrome
(там медиауведомление с кнопками), а обёртка — это «иконка и без адресной строки».


## Правила, зафиксированные в архитектуре

| Правило | Почему |
|---|---|
| Раздаёт только Android, iOS — никогда | iOS не даёт приложению фоновую раздачу файлов другим устройствам |
| Только на зарядке и Wi-Fi | иначе раздача съедает батарею и мобильный трафик |
| 1–2 пира на трек, не swarm | для mp3 3–10 МБ сто соединений — оверхед, а не скорость |
| Телефон качает всегда, раздаёт — по условиям | качать нужно в метро и на LTE, раздавать — только «на зарядке» |
| Медиа не проходит через VPS | сервер только сигналинг; иначе 1 vCPU становится бутылочным горлышком |

Условия проверяются перед стартом сервиса и перепроверяются при смене сети/питания.
Не выполнились — сервис останавливается сам, уведомление убирается.

## Многопользовательский контекст

Телефон — узел **одного** пользователя: `peer_id` принадлежит его `user_id`, чужие лайки,
история и библиотека ему не видны. Раздача при этом идёт **другим людям**
(`share_scope='users'`) — ровно ради этого и нужен foreground-сервис. `endpoint` чужого
пира приложению не нужен: для соединения достаточно `peer_id` и сигналинга через
`/api/rtc/*` (решено не отдавать его вообще; в коде сервер пока возвращает — этап P3).
Попасть в сервис можно только по инвайт-ссылке от владельца.
Подробности — [decisions.md](../decisions.md), этапы P2/P3 в [plan.md](../plan.md).

## Что нужно в манифесте

```xml
<uses-permission android:name="android.permission.INTERNET" />
<uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" />
<uses-permission android:name="android.permission.FOREGROUND_SERVICE" />
<uses-permission android:name="android.permission.FOREGROUND_SERVICE_DATA_SYNC" />
<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />

<service
    android:name=".share.ShareService"
    android:exported="false"
    android:foregroundServiceType="dataSync" />
```

`dataSync` — правильный тип для «отдать файлы и лечь». `connectedDevice` тянет
Bluetooth-разрешения и здесь не нужен.

## Условия раздачи

```kotlin
object ShareConditions {
    fun isCharging(context: Context): Boolean {
        val manager = context.getSystemService(Context.BATTERY_SERVICE) as BatteryManager
        return manager.isCharging
    }

    fun isUnmetered(context: Context): Boolean {
        val manager = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        val network = manager.activeNetwork ?: return false
        val caps = manager.getNetworkCapabilities(network) ?: return false
        return caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
    }

    fun canShare(context: Context): Boolean = isCharging(context) && isUnmetered(context)
}
```

Мобильный трафик исключаем намеренно: «раздать по LTE» — это чужие деньги и батарея.

## Foreground-сервис

```kotlin
class ShareService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var signaling: Job? = null

    override fun onCreate() {
        super.onCreate()
        startForeground(NOTIFICATION_ID, buildNotification())
        signaling = scope.launch { runSignalingLoop() }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (!ShareConditions.canShare(this)) {
            stopSelf()
            return START_NOT_STICKY
        }
        return START_STICKY
    }

    private suspend fun runSignalingLoop() {
        while (isActive && ShareConditions.canShare(this)) {
            val signals = api.rtcPoll(peerId, peerSecret)
            for (signal in signals) {
                when (signal.kind) {
                    "offer" -> acceptOffer(signal)   // setRemoteDescription → answer
                    "ice" -> addIceCandidate(signal)
                    "bye" -> closeSession(signal.sessionId)
                }
            }
            delay(1_000)
        }
        stopSelf()
    }

    override fun onDestroy() {
        signaling?.cancel()
        scope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun buildNotification(): Notification =
        NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("DMU раздаёт музыку")
            .setContentText("Только на зарядке и Wi-Fi")
            .setSmallIcon(R.drawable.ic_share)
            .setOngoing(true)
            .build()
}
```

`START_STICKY` не поднимает сервис с нуля после убийства процесса, но перезапускает
его, если система убила сервис, а не приложение. Условия всё равно перепроверяются
в `onStartCommand`.

## Протокол DataChannel (тот же, что в `worker/rtc.py`)

Сообщения управления — JSON-строки, данные — бинарные чанки по 16 КБ. Протокол
**диапазонный**: качающий просит кусок файла, а не весь файл.

| Направление | Сообщение |
|---|---|
| качающий → держатель | `{"op":"get","hash":"<sha256>","offset":0,"length":65536}` |
| держатель → качающий | `{"op":"meta","found":true,"size":5242880,"offset":0,"length":65536}` |
| держатель → качающий | бинарные чанки по 16 КБ, ровно в запрошенном диапазоне |
| держатель → качающий | `{"op":"done"}` |
| держатель → качающий | `{"op":"error","message":"..."}` |

Качающий обязан проверить sha256 всего файла: размер и хеш — единственная защита
от битого или подменённого файла.

## Рой и лимит 0.1 МБ с пира

Главная истина: это торрент-сеть, и она не должна сажать батарею.

- С одного пира берём **не больше 0.1 МБ за трек**. Трек 5 МБ — это 50 пиров,
  10 МБ — 100. Популярное раздаётся роем, редкое качается с источника.
- Одновременно держим **3–4 соединения**, не 50. Остальные пиры ждут в очереди.
- Если суммарной ёмкости пиров меньше размера файла — **P2P не начинаем**,
  качаем из источника целиком. Смешивать нельзя: источник не отдаёт по Range.
- Раздача на Android — только на зарядке и Wi-Fi, в foreground-сервисе, с лимитом
  отдачи. На батарее и мобильном трафике сервис останавливается.
- Пир отдаёт ровно `min(запрос, остаток файла, остаток своего лимита)` и не больше.

## ICE: ждать gathering, а не слать trickle

Наш Python-клиент на aiortc 1.16 собирает кандидатов **non-trickle**: `icecandidate`
не приходит, адреса встраиваются в `localDescription.sdp` после завершения сбора.
Android-клиент должен вести себя так же — иначе получится «offer без адресов»:

```kotlin
peerConnection.setLocalDescription(offer, object : SdpObserver {
    override fun onSetSuccess() {
        // Ждём ICE complete, затем отправляем peerConnection.localDescription.sdp.
    }
    override fun onSetFailure(error: String?) { /* закрыть сессию */ }
    override fun onCreateSuccess(desc: SessionDescription?) { /* ... */ }
    override fun onCreateFailure(error: String?) { /* ... */ }
})
```

Если Android-стек шлёт trickle, сервер его перешлёт, и Python-клиент применит
`ice`-сигналы. Обратное неверно: non-trickle SDP должен быть полным к моменту отправки.

## Чего у Android-раздачи нет

- **Шифрования «поверх WebRTC»** — не нужно: DataChannel уже идёт по DTLS.
- **Своего hole punching** — ICE/STUN делает WebRTC.
- **TURN-релея в v1** — кто не пробился, качает из источника. TURN добавим,
  если доля неудач окажется заметной.
