# HANDOFF — Dmu

Обновлено: 2026-12-25 · сессии «Главная: станция lo-fi», «ревью UI 0.1.44», «техдолг»,
«per-track жанры, поджанры и discovery YouTube», «фикс фонового обогащения и подгрузки»,
«удаление P2P/воркера и деплой БД v14», «статистика прослушивания в клиентах и БД v15»,
«подкасты: БД v16, сервер и KMP-клиенты», «подкасты: починка 0.1.54 и БД v17».

## Цель

Свой музыкальный сервис: VPS-мозг (каталог, волна, лайки, резолв, дашборд, без хранения
аудио) + KMP-клиенты Android/Windows в `client/` + веб-PWA. P2P/WebRTC и ПК-воркер удалены
2026-12-21 (решение Demer; миграция БД v14).

## Состояние (проверяемое)

- `music.demerdxbx.ru`: `/` 200, `dmu-core` active; схема БД **v17** (2026-12-25):
  подкасты (`podcast_shows`, `podcast_episodes` с `episode_number`, `podcast_favorites`,
  `podcast_progress`). Ранее v16 добавила таблицы подкастов, v15 — `stats_daily`/`stats_monthly`,
  v14 удалила P2P/воркер. Новое в подкастах: `/api/podcasts/home|search|favorites|continue|progress`,
  `DELETE /api/podcasts/progress/{episode_id}` (убрать из «Дослушать»), карточка
  `/api/podcasts/{id}?limit=&offset=` (пагинация, `episodes_total`/`has_more`),
  лайк шоу → избранное/подписка, звук `/api/podcasts/episodes/{id}/stream` (302 + `proxy=1`),
  обложки; RSS-ленты до 32 МБ качаются потоково с потолком и разбираются `iterparse`.
  В KMP-клиентах вкладка «Подкасты» (3 подвкладки), скорость 0.5–2.0× через
  `ActivePlayerController`, обложки в списках/плитках через `pd_` → `/api/podcasts/{id}/cover`,
  пагинация выпусков по 50, номер выпуска (`itunes:episode` / из заголовка), дата/длительность
  и разделители, «Убрать» из «Дослушать» (крестик на десктопе, долгое нажатие на Android),
  автопереход по кругу, «Прослушано» ≥95%, ошибка с «Повторить» при отказе потока.
  Подкасты не автоскачиваются и не попадают в музыку/статистику.
- Сервер: `stations.py` + `home._work_music_shelf` — полка `mood:work` «Музыка для работы»
  (плейлист Deezer `6399372064` «Lofi Girl's favorites», фильтр explicit/вокала, до 20 треков,
  сдвиг окна по дням); `wave.wave_for_user(..., station="work")` — бесконечная станция,
  `exclude` + заворот по кругу, `seed.mode=station`.
- `sources.resolve`: два этапа — быстрый HitMo под `_RESOLVE_LOCK` (ожидание не дольше
  `RESOLVE_WAIT_TIMEOUT=15 с`, без запоминания неудачи от «занят»), затем тяжёлый YouTube
  под отдельным семафором `_YOUTUBE_SEM` (2 процесса). Пока один ждёт `yt-dlp`, HitMo-трек
  другого не блокируется; одинаковые клики трека закрыты per-track замком; фоновый прогрев
  греет только HitMo и YouTube в фоне не запускает.
- Фоновое обогащение: `youtube_meta.fetch_meta` и `discovery._run_flat` разбирают валидный
  частичный JSON от `yt-dlp --ignore-errors` даже при коде 1 (раньше это было вечное падение
  и постоянный `yt-dlp` каждые ~20 с); `enrich_loop` растит backoff до суток на повторных
  ошибках, `_enqueue_missing_genres` кладёт выбранные треки + хвост пула с лимитом 60.
- `subsonic.py` на проде = репозиторий; Bearer device-токен на `/rest/ping.view` покрыт тестом.
- Тесты: **878 pytest + 68 node** (`pwsh -File scripts/test.ps1`); клиент: `:shared:test`,
  `:desktop:test` (+ `:app:compileDebugKotlin`, `:desktop:compileKotlin`) зелёные.
  Подкасты: `core/tests/test_podcast_rss.py`, `test_podcasts.py`, `test_podcast_routes.py`,
  `test_migration_v16.py`, `test_migration_v17.py`; клиент — `PodcastDataTest`,
  `PodcastPlaybackTest`, `PodcastPlayerTest`, `ActivePlayerControllerTest`;
  дизайн/задачи — `docs/plans/2026-12-22-dmu-podcasts-*.md`.
  Схема v17 выкачена на VPS, APK/Windows 0.1.54-dmu (68/1054) собраны и опубликованы;
  ручной smoke подкастов на устройствах — открытая петля приёмки.
- Артефакты **0.1.54-dmu**: `build/DMU.apk` (code 68), `build/DMU-windows.zip` (code 1054);
  опубликованы `/version.json`, `/DMU.apk`, `/desktop-version.json`, `/DMU-windows.zip` в
  `/home/demer/dmu/web`. В 0.1.54: починка подкастов — ленты >5 МБ, обложки в списках,
  пагинация/номера/разделители выпусков, рабочая скорость звука, «Убрать» из «Дослушать».
  В 0.1.53: раздел «Подкасты» (3 вкладки, прогресс, скорость,
  автопереход по кругу, 302/прокси). `sw.js` — `dmu-shell-v14`. В 0.1.52: личная статистика
  прослушивания (неделя/месяц/год, жанры, топы, сдвиги предпочтений), `qualified` ≥30 с в
  `ListenMeter`/`listen.mjs`; в 0.1.51 вкладка «Любимое» в офлайне показывает скачанное;
  в 0.1.50 гибридный стрим `fallback=1` → CDN с повтором `proxy=1`; в 0.1.49 ключ кэша
  потоков `stream:v2:`.
- `/rest/stream` и `/rest/download`: с `fallback=1` HitMo по умолчанию идёт 302-м на CDN
  (мимо VPS), с `proxy=1` — через VPS; старые клиенты без `fallback=1` проксируются для
  совместимости. `sources.pick_hitmo` выбирает оригинал без live/remix/cover и ближайший
  по длительности, затем старую загрузку (исправлен выбор `Life Goes On [UnreleasedLive]`).
- Чипы поджанров на Главной: сервер отдаёт только листья, по которым после
  фильтров волны есть треки (`track_genres.available_leaves` + `_playable_leaves`);
  на клиенте чип подсвечивается на время запроса, а пустой ответ показывается
  нижним уведомлением с автоскрытием (обе платформы).
- Фолбэк обложек: при отсутствии/ошибке загрузки cover art на Android и desktop
  показывается `dance_01.png` (через общий `CoverArtImage` в sharedUi).
- Per-track жанры: `track_sources`/`track_genres`/`track_enrich_queue`; фон `enrich_loop`
  (Deezer-альбом + YouTube-метаданные через `youtube_meta`/`discovery`), MusicBrainz —
  только fallback; волна: `track_genres=1|0`, `genre`, `subgenre`; Главная — чипы
  `subgenres`; клиент — чипы и тумблер «Жанры по трекам в волне» в настройках;
  discovery YouTube (`discovery.py`) читает кэш и добирает фоном.

## Решения и почему (коротко)

- **Станция отдельно от персональной волны:** `station=work` игнорирует историю и не
  смешивается с taste-профилем; пул один с полкой, значит полка и волна не расходятся.
- **Клиенты играют полку станции как `PlaybackContext.Wave(station=...)`**: автодозаправка
  50 треков, `allowExisting=true` после заворота пула; вкладку «Волна» станция не
  перехватывает (`shouldExpandPlayerOnWaveEntry`/`shouldAutoStartWave` смотрят `station == null`).
- **0.1.44 UI-фиксы:** вход на «Волну» из станции снова раскрывает плеер; текст не
  перетирается старым запросом и грузится на новом треке; Welcome показывается один раз
  (`welcome_seen` в DataStore/DesktopPrefs); `statusBarsPadding` убран с экранов внутри
  Scaffold; Login safe-insets/спиннер/пустой пароль; поиск показывает ошибку/мин. 2 символа;
  FAB не перекрывает список; очередь без лишнего нижнего отступа; баннер обновления
  локализован и не наезжает на «Продолжить»; у Главной есть refresh, у альбома/плейлиста —
  pull-to-refresh и пункт меню; громкость главного/мини-плеера через общий `VolumeController.state`;
  десктоп-окно ≥800×560 с запоминанием размера/позиции; настройки десктопа локализованы
  и ограничены 720dp; язык по умолчанию — системный; заголовок `mood:work` локализован.
- **Тексты/язык:** новые ключи добавлены в `keys/en/ru/tr/de.json`; `appLanguageOf(null)`
  теперь `SYSTEM` (русская ОС открывает русский, иначе EN); явно выбранный язык сохраняется.

## Открытые петли

- **Приёмка 0.1.54 руками:** телефон/десктоп — обновление до 0.1.54, подкасты: проблемные
  шоу открываются (лента >5 МБ), обложки видны в полках/ списках, выпуски пагинируются,
  есть номера/даты/длительности/разделители, скорость 0.5–2.0× реально меняет темп, из
  «Дослушать» выпуск убирается крестиком (ПК) и долгим нажатием → «Убрать» (Android).
  Ранее 0.1.52: «Настройки → Статистика прослушивания» (неделя/месяц/год, донат/топы,
  клик по артисту); 0.1.51: офлайн-вкладка «Любимое», гибридный стрим, чипы поджанров.
- **TECH_DEBT (осталось):** E3 клиентский резолв YouTube; `/api/download/{id}` из
  источника; owner-UI пользователей/инвайтов в `/admin`; вывоз бэкапов БД вне VPS.
- **Документация:** STATUS/HANDOFF/TECH_DEBT актуальны на 2026-12-21; устаревшие
  архивные `plan.md`, `TASKS.md`, `questions.md`, `tempus-contract.md`, `docs/TECH_DEBT.md`
  удалены. `decisions.md` — журнал истории (с решением 24 об удалении P2P/воркера);
  `docs/plans/` — архив датированных дизайнов, см. `docs/plans/README.md`.
- **P2P/воркер удалены:** `worker/` целиком, `hitmo.py` перенесён в `core/app/hitmo.py`;
  `media.py` и `player.py` больше не ходят в туннель ПК; импорт ставит лайк без задания.
  На сервере удалён `/home/demer/dmu/worker`.
- **Хвост резолва:** YouTube 13–60 с, при «я не робот» — HitMo/превью; серверный поиск
  сериализован (один за раз), второй клик ждёт до 15 с.

## Дальше — 3 шага

1. Пройти чеклист приёмки 0.1.51 руками (выше).
2. Взять один из долгов: owner-UI пользователей/инвайтов в `/admin` или вывоз бэкапов БД
   на домашний ПК (pull по SSH + `PRAGMA integrity_check`).
3. Следующий крупный долг из TECH_DEBT: клиентский резолв YouTube (E3) или
   `/api/download/{id}` из источника.

## Не делать заново

- Не пересобирать APK/десктоп из-за серверных правок; клиент — `client/`, сервер — `core/`.
- Не возвращать YouTube первым: `provider_order` = HitMo → YouTube.
- Не править пароли в БД руками — только `scripts_users passwd` (веб-хеш и Subsonic-шифр
  должны совпадать).
- Не удалять скачанное у пользователя при обновлении APK: подпись debug-keystore одна
  (`~/.android/debug.keystore` — бэкапить).
- Не искать текущий статус в `decisions.md` и `docs/plans/`: это журнал истории и архив
  дизайнов; правду смотреть в STATUS/HANDOFF/TECH_DEBT.

## Где копать

- Деплой сервера: `scp -r core/app demer-ee:/home/demer/dmu/` (раскладка — `core/deploy/layout.py`),
  затем `sudo systemctl restart dmu-core` (старт ~3–20 с). `worker/` на сервер больше не едет.
- Сборка/публикация: APK — `pwsh -File scripts/build_apk.ps1 -Release -Publish` (→
  `build/DMU.apk` + `version.json`); десктоп — `pwsh -File scripts/build_desktop.ps1 -Publish
  -RemoteHost demer-ee` (→ `build/DMU-windows.zip` + `desktop-version.json`).
- Тесты: `pwsh -File scripts/test.ps1`; клиент — `cd client && .\gradlew.bat :shared:test
  :desktop:test`.
- Сервер: `core/app/{home,stations,wave,sources,catalog,listens,podcast_rss,podcasts}.py`,
  `core/app/routes/{api,browsing,media,player,usage,podcasts}.py`,
  `core/web/{app.mjs,lib.mjs,sw.js}`.
- Клиент: `client/shared/src/main/kotlin/.../{playback,data}`, `client/sharedUi/.../ui/screens`,
  `client/desktop/.../desktop/{Main,MpvPlayerController,MiniPlayer,DesktopSettings}.kt`,
  `client/app/.../MainActivity.kt`.
- Долги и решения: [TECH_DEBT.md](TECH_DEBT.md), [decisions.md](decisions.md),
  [STATUS.md](STATUS.md); свежие планы — `docs/plans/`.
