# HANDOFF — Dmu
Обновлено: 2026-12-01 · из сессии `ses_e03015a49ffe0C5sUNh0F4JDnd` «Доделать Dmu по STATUS.md»

## Цель
Доделать Dmu (свой Spotify на VPS): конечный результат — нативное Android-приложение
на форке **Tempus**, а не WebView-обёртка сайта.

## Состояние (проверяемое)
- Прод <https://music.demerdxbx.ru> живой, отдаёт оболочку `dmu-shell-v10` (проверено снаружи 2026-12-01).
- Код: `main`, последний коммит по Dmu `0157f79` (persistent storage); `origin/main == HEAD`,
  рабочее дерево по `02_Projects/Dmu` чистое.
- Тесты 2026-12-01: **612 pytest passed** (81.74 с) + **53 node passed** (`pwsh -File scripts/test.ps1`).
- `STATUS.md` отстаёт: дата 2026-11-21, оболочка v9, 600 pytest — не содержит v10, сборку
  Tempus и историю с паролем.
- Пароль в `02_Projects/Dmu/worker/.env` (строка `DMU_PASSWORD`) не менялся с 2026-11-15.

## Решения и почему
- Сегодняшний офлайн-путь — **PWA из Chrome** (оболочка в service worker, лайки в IndexedDB,
  офлайн-очередь лайков, локскрин-плеер). Работает без установки APK.
- WebView-обёртка `android/wrapper` (`dmu.apk`, 12.7 КБ) — **тупиковая ветка**: в WebView нет
  настоящего фона/локскрина, без сети показывает «нет интернета». В итог не идёт.
- Конечная база — форк **Tempus** (открытый Subsonic-клиент, `eddyizm/tempus`): собирается
  на машине (Gradle 9.8, Android SDK 37), ставится, принимает наш сервер как Subsonic-сервер.
- Сервер уже кормит Subsonic-клиенты: `/rest/stream` и `/rest/download` идут в интернет-источник,
  когда ПК выключен (коммит `bf9acf2`).
- Пароль в APK не зашивается (APK — zip), вход руками один раз + HttpOnly-cookie, `allowBackup=false`.
- Скрипты отдаются `cache-control: no-cache` (`core/app/main.py:139`), чтобы WebView не держал старый JS.
- Кэш конечного CDN-адреса и прогрев волны замерены на VPS: YouTube 0.45→0.05 с, HitMo 0.63→0.24 с.

## Открытые петли
- **Сменить пароль:** он попал открытым текстом в дамп иерархии эмулятора и в переписку
  (2026-11-21 15:13). На сервере:
  `cd /home/demer/dmu && set -a; . ./.env; set +a` и `.venv/bin/python -m app.tools.passwd --user demer`.
  После: обновить `DMU_PASSWORD` в `worker/.env`, перелогиниться в вебе и в Tempus.
- Смены пароля в диалоге не было; `worker/.env` с 15.11 не трогали.
- Demer не подтвердил, что звук на телефоне пошёл после v9/v10 (последний фикс — `play()` до `await`).
- Вход в Tempus и воспроизведение трека с серверного источника ни разу не проверены.
- Клон Tempus лежит в `C:\Users\Demer\AppData\Local\Temp\opencode\tempus` (временная папка),
  APK там нет — сборку `app-tempus-debug.apk` (29.4 МБ) придётся повторить.
- `STATUS.md` / `plan.md` / `decisions.md` не отражают v10 и решение «PWA сейчас, форк Tempus дальше»
  (в `decisions.md` последнее — решение 23).

## Дальше — 3 шага
1. Сменить пароль на сервере, обновить `worker/.env`, перелогиниться в вебе и Tempus (10 мин).
2. Собрать Tempus (`.\gradlew assembleDebug` в клоне, APK → `app/build/outputs/apk/`), войти
   (`https://music.demerdxbx.ru`, пользователь `demer`, пароль из `worker/.env`) и сыграть трек —
   это проверка `/rest/stream` на живом источнике.
3. Если играет — записать решение о форке в `decisions.md` и обновить `STATUS.md` под v10.

## Не делать заново
- Не полировать WebView-обёртку, не пересобирать `dmu.apk` под веб-фиксы: обёртка грузит сайт,
  новый APK для правок веба не нужен.
- Не делать хостинг APK на сервере и кнопку «Приложение для Android» — предложено и отклонено
  переходом на нативный путь.
- Тихое обновление самоподписанного APK невозможно (только Play Store / device-owner).
- Не переделывать сделанное: докачка любимого, keep-alive клиент + кэш адреса, таймаут
  `/rest/stream`, прогрев (`POST /api/warm`, `WARM_LIMIT=3`), превью-первым, импорт Яндекса
  одной кнопкой (`POST /api/import/yandex/all`, лимит 60), persistent storage.
- Android-эмулятор убит, фоновых процессов и агентов нет.

## Где копать
- Статус и планы: [STATUS.md](STATUS.md), [plan.md](plan.md), [decisions.md](decisions.md), [android/README.md](android/README.md).
- Сервер: `core/app/main.py` (no-cache, lifespan), `core/app/routes/player.py` (клиент, кэш, прогрев),
  `core/app/routes/media.py` (`/rest/stream`), `core/app/routes/api.py` (`/api/warm`).
- Веб: `core/web/app.mjs`, `core/web/lib.mjs`, `core/web/sw.js` (`dmu-shell-v10`), тесты `core/web/tests/*.mjs`.
- Деплой: `scp -r core/app core/web demer-ee:/home/demer/dmu/` + `sudo systemctl restart dmu-core`;
  бэкапы `app.bak-YYYYMMDD` / `web.bak-YYYYMMDD`; VPS 1 vCPU / 1 ГБ, `MemoryMax=200M`.
- Тесты: `.\.venv\Scripts\python.exe -m pytest -q`, `pwsh -File scripts/test.ps1`.
- Полный диалог: `C:\Users\Demer\.cache\opencode\handoff\ses_e03015a49ffe0C5sUNh0F4JDnd\dialog.md`.
