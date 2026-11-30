# HANDOFF — Dmu
Обновлено: 2026-12-01 · из сессии `ses_e03015a49ffe0C5sUNh0F4JDnd` «Доделать Dmu по STATUS.md»

## Цель
Свой Spotify на VPS (`music.demerdxbx.ru`); конечная цель — нативное Android-приложение на форке
**Tempus**, а не WebView-обёртка. Demer: «на телефоне ничего не работает», версия APK неизвестна.

## Архитектура (кто с кем)
- Клиенты: веб/PWA, WebView-APK `ru.demerdxbx.dmu`, Tempus (Subsonic). Телефон → Caddy (443) →
  `172.18.0.1:8080` `dmu-core` (FastAPI+SQLite, systemd, 1 vCPU/1 ГБ, `MemoryMax=200M`).
- `dmu-core` сам достаёт звук (`yt-dlp` на VPS + HitMo, allowlist https/домены) и отдаёт транзитом;
  аудио на VPS не хранится (база `/home/demer/dmu/data/dmu.db`).
- `dmu-core` → ПК-воркер по обратному SSH-туннелю `ssh -N -R 18090:127.0.0.1:8090 demer-ee`
  (порт на VPS = `DMU_TUNNEL_PORT`); воркер отдаёт `/stream`, `/download`.
- Воркер → `dmu-core`: `/api/network/register`, `/api/jobs/next|/{id}`, `/api/rtc/{signal,poll}`,
  пульс 20 с; шлёт `tunnel_port`/`tunnel_url` → `peers`. Порядок: кэш → пиры → туннель → источник.
- WebRTC: VPS только сигналинг (`offer/answer/ice`, TTL 120 с), медиа пир→пир; код `worker/rtc.py`
  (aiortc) + `core/app/routes/rtc.py`. Воркер делает `RTCPeerConnection()` без ICE-серверов
  (`rtc.py:630,774`) — STUN/TURN нет, P2P между NAT не проверен; на телефоне P2P нет.
- Subsonic: `/rest/*` для Tempus; `stream`/`download` идут к держателю (ПК), при выключенном ПК —
  в интернет-источник (`bf9acf2`). `ping` живой: `type: dmu`, serverVersion 0.1.0.

## Состояние (проверяемо)
- Прод 2026-12-01: `healthz` 200; `sw.js` → `dmu-shell-v10`; `/rest/ping.view` отвечает JSON
  (code 40 на неверный пароль); `/dmu.apk` → 404.
- Git `main`: последний по Dmu `0157f79` (21.11, v10); HEAD `95d4afc` — хендофф/скиллы; дерево чистое.
- Тесты не гонялись. В диалоге последнее — 611 pytest + 52 node после `9a86523`; прошлый HANDOFF — 612+53.
- WebView-APK: `android/wrapper/build/dmu.apk`, 12 753 Б, `versionName 1.0` (build.ps1), minSdk 24/
  target 34, подпись `%LOCALAPPDATA%\Dmu\dmu.jks`; внутри cookie-сессия, пароля нет.
- Tempus: 21.11 собрался (`app-tempus-debug.apk`, 29.4 МБ), но клон `%TEMP%\opencode\tempus` пуст —
  APK нет, сборка с нуля. `adb devices` пуст; `STATUS.md` / `plan.md` / `decisions.md` отстают.

## Как узнать версию на телефоне
- `adb shell dumpsys package ru.demerdxbx.dmu | Select-String versionName`; пакет Tempus —
  `adb shell pm list packages -3`. Без кабеля: Настройки → Приложения → Dmu / Tempus → «Версия».
- Иконка `Dmu` = WebView-обёртка 1.0, `Tempus` = нативный клиент. Веб-слой отдельно:
  `curl -s https://music.demerdxbx.ru/sw.js | findstr VERSION` → `dmu-shell-v10`.

## Решения и почему
- **PWA сейчас:** оболочка в service worker, лайки в IndexedDB, офлайн-очередь, persistent
  storage (v10) — единственное, что работает офлайн без APK.
- **WebView-обёртка — тупик:** нет фона/локскрина/офлайна; делалась как костыль «через 40 минут».
- **Нативный путь — форк Tempus:** чистый Subsonic-клиент, бэкенд уже покрывает нужное подмножество
  ([tempus-contract.md](tempus-contract.md)). Пароль в APK не зашивается (zip) — cookie + `allowBackup=false`.
- Новый APK под веб-фиксы не нужен (обёртка грузит сайт, `no-cache` в [main.py](core/app/main.py:139)).
  Замеры VPS: YouTube 0.45→0.05 с, HitMo 0.63→0.24 с.

## Открытые петли
- **Сменить пароль:** засветился 21.11 в дампе иерархии эмулятора, `worker/.env` не менялся с 15.11.
  `cd /home/demer/dmu && set -a; . ./.env; set +a`, `.venv/bin/python -m app.tools.passwd --user demer`;
  обновить `DMU_PASSWORD` в `worker/.env`, перелогиниться в вебе и Tempus.
- «Ничего не работает» не локализовано: неизвестны приложение, версия, этап (вход/звук/офлайн).
  В Tempus вход и воспроизведение ни разу не проверены, APK отсутствует.
- Android-раздача (`dataSync`, зарядка + Wi-Fi) — только спецификация [android/README.md](android/README.md).
- P3: `lookup`/`availability` требуют `endpoint IS NOT NULL` (`network.py:314`, `api.py:266`),
  хотя `tunnel_port` есть — пир без публичного адреса держателем не считается.
- Caddy логирует `p=`/`t=` (решение 8 не сделано); статус-файлы не знают про v10/Tempus/пароль.

## Дальше — 3 шага
1. Определить приложение и версию на телефоне (иконка/Настройки/adb), сверить `dmu-shell-v10`, переустановить.
2. Сменить пароль и `worker/.env`, перелогиниться; воспроизвести «ничего не работает» на конкретном
   приложении, для APK снять `adb logcat`.
3. Пересобрать Tempus (`.\gradlew assembleDebug`), поставить, войти (`https://music.demerdxbx.ru`,
   `demer`), сыграть трек при выключенном ПК — проверка `/rest/stream` из источника; заиграло → форк.

## Не делать заново
- Не полировать WebView-обёртку, не пересобирать `dmu.apk` под веб-фиксы; не хостить APK на сервере
  и не делать кнопку «Приложение для Android» — отклонено.
- Тихое обновление самоподписанного APK невозможно (только Play Store / device-owner).
- Не переделывать: докачку любимого, keep-alive + кэш CDN, таймаут `/rest/stream`, прогрев
  (`POST /api/warm`, `WARM_LIMIT=3`), превью-первым (`play()` до `await`), Яндекс-импорт (лимит 60),
  persistent storage. Старый клон Tempus не искать — пуст, нужен свежий `git clone`.

## Где копать
- [STATUS.md](STATUS.md), [plan.md](plan.md), [decisions.md](decisions.md),
  [tempus-contract.md](tempus-contract.md), [android/README.md](android/README.md).
- Сервер: `core/app/routes/{media,player,network,rtc,api}.py`, `core/app/main.py`, `core/deploy/README.md`;
  веб: `core/web/{app.mjs,lib.mjs,sw.js,index.html}`; воркер: `worker/{main,client,rtc,resolver,hitmo}.py`.
- Деплой: `scp -r core\app core\web demer-ee:/home/demer/dmu/` + `sudo systemctl restart dmu-core`; тесты: `pwsh -File scripts/test.ps1`.
- Полный диалог: `C:\Users\Demer\.cache\opencode\handoff\ses_e03015a49ffe0C5sUNh0F4JDnd\dialog.md`.
