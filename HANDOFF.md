# HANDOFF — Dmu

Обновлено: 2026-12-01 · из сессии `ses_dce3eb26bffeRWC4fF9NUQkrIW` «Ускорение загрузки треков в dmu»

## Цель

Свой музыкальный сервис: VPS-мозг (каталог, волна, лайки, резолв, без хранения аудио) + клиенты,
где любимое лежит на устройстве. Курс — **мобильный клиент Android** (форк NaviCloud в KMP), ПК отложен.

## Состояние (проверяемое)

- Сервер `music.demerdxbx.ru`: `/` 200, `/rest/wave?count=5` 200, `dmu-core` — active. `/healthz` отдаёт **404** (не признак падения).
- Задеплоенное = локальному: sha256 `app/covers.py` `4435ae17…`, `app/routes/media.py` `3c068d16…` совпали с `/home/demer/dmu`.
- `/version.json`: **0.1.8-dmu, code 27**, sha256 `2e9a7837…bc9d61`, 78 836 252 байт; локально тот же хеш у `build/DMU.apk`, `build/DMU-0.1.8.apk`, `Desktop\DMU-0.1.8.apk`.
- Клиент: `versionCode = 27` ([build.gradle.kts](client/app/build.gradle.kts:18)), git чистый, HEAD `ff8ed19`.
- Воркспейс: `ade81d2` (HEAD), клиент — `client/` со своим git.
- Аккаунты (`scripts_users list` на сервере): `demer` owner, 294 лайка, 31 трек за 30 дн.; `karina_m` user, 0/0/0.
- Тесты по сессии: сервер **655** pytest зелёных, `:shared:test` зелёный; полный прогон в этой сессии не запускался.

## Решения и почему

- **HitMo первым для всех**, YouTube — запас (yt-dlp 13–21 с, googlevideo 0,06–2,4 МБ/с); зеркала HitMo параллельно, таймаут 6 с (decisions 12).
- `/rest/stream` и `/rest/download` для HitMo отдают **302 на CDN** — звук мимо VPS (E0).
- Загрузки в клиенте: 3 нитки, 3 попытки, атомарный счётчик; в настройках «N из M любимых» (13).
- Офлайн-очередь держит `DownloadService` (`dataSync` + partial wake-lock), не WorkManager (14).
- Скачивание обновления держит `UpdateService` (`dataSync` + wake-lock), прогресс в синглтоне `UpdateDownloads` (16).
- Промах обложки — **404**, а не 200 с конвертом; версионные ключи кэша `c2:` (API) и `art2:` (картинки) (15).
- Выгрузка обложек: single-flight на адрес, семафор 6, один повтор, общий keep-alive клиент (17).
- Вкладки «Любимое» и «Скачанное» слиты в одну (зелёная галочка = на устройстве); поиск — строкой на главной, внизу два таба; вход — логин+пароль, адрес зашит (0.1.5/0.1.8).
- Подпись debug keystore одна для debug/release → всегда ставится поверх, скачанное сохраняется.

## Открытые петли

- **Приёмка 0.1.8 на телефоне**: картинки артистов стабильны, «Треки» не пусты, вход в 2 поля, обновление доезжает при погашенном экране.
- **`karina_m`**: пароль задан руками, короткий и словарный → сменить (`scripts_users passwd`), если аккаунт не тестовый.
- Убил приложение после скачивания APK — флаг «скачано» теряется (он в памяти), сам файл в кэше остаётся.
- Нет `BOOT_COMPLETED`: после перезагрузки телефона очередь поднимется только с запуском приложения.
- Хвост резолва: 1 из 20 треков 15+ с; ~2 из 8 нет ни на HitMo, ни на YouTube (пустой ответ 70) → E3 (клиентский резолв YouTube).
- Документация отстала: [HANDOFF.md](HANDOFF.md) (20:28) и [TASKS.md](TASKS.md) (20:25) описывают 0.1.4–0.1.5; `STATUS.md`, `plan.md`, D2/D3 — вообще v1.
- **Demer-3**: сменить засветившийся пароль и `worker/.env`.
- Импорт Яндекс.Музыки в приложении: только исследование (A — OAuth device flow 2–3 дня, B — WebView 2 дня, C — вставка списка 0,5 дня), Demer сказал «пока забыли».

## Дальше — 3 шага

1. Телефон: обновиться до 0.1.8 и проверить картинки артистов, вкладку «Треки», вход в два поля, обновление при погашенном экране.
2. Второе устройство: вход `karina_m` → каталог открывается, «Любимое» пустое.
3. Счётчик отказов по провайдерам в лог сервера → по доле решить про E3.

## Не делать заново

- Не пересобирать APK из-за серверных правок — каталог, обложки, поиск, `search3` живут на сервере.
- Не удалять приложение при обновлении: подпись `c8f2dee2…aa72de` одна, ставится поверх (ключ `~/.android/debug.keystore` — бэкапить).
- Не искать причину пустых вкладок/битых плиток на сервере — это были телефонные кэши, ключи уже версионированы.
- Не возвращать YouTube первым и не гонять HitMo транзитом через VPS.
- Не править пароли в базе руками — разойдутся веб-хеш и Subsonic-шифр; только `scripts_users passwd`.
- `DMU-0.1.2-setup.apk` из `build/` удалён; актуальный — `build/DMU.apk`.

## Где копать

- Деплой: `scp core/app/<файл> demer-ee:/home/demer/dmu/app/` (роуты — в `app/routes/`), затем `sudo systemctl restart dmu-core`; старт ~20 с, `curl` сразу после может отдать 000.
- Сборка/публикация: `pwsh -File scripts/build_apk.ps1` (→ `build/DMU.apk`), `-Publish` кладёт APK + `version.json` в `web/`.
- Тесты: `pwsh -File scripts/test.ps1`; клиент — `client/gradlew.bat :shared:test`.
- Сервер: `core/app/{covers,sources,wave,importer}.py`, `core/app/routes/{media,browsing,lists,player}.py`, CLI `core/app/scripts_users.py`.
- Клиент: `client/app/.../data/{DownloadRepository,DownloadService}.kt`, `client/app/.../update/{AppUpdater,UpdateService,UpdateDownloads}.kt`, `client/sharedUi/.../ui/screens/{library,home,login}`.
- Решения: [decisions.md](decisions.md) (12–17). Живой чеклист: [TASKS.md](TASKS.md). Пользователи: [README.md](README.md) → «Пользователи сервиса».
- Полный диалог: `C:\Users\Demer\.cache\opencode\handoff\ses_dce3eb26bffeRWC4fF9NUQkrIW\dialog.md`
