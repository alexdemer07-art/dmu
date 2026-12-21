# Жанры по трекам из нескольких источников — задачи

Дизайн: [2026-12-21-track-genres-design.md](2026-12-21-track-genres-design.md).

## T1 — Нормализовать YouTube-теги в словарь Demer

**Goal:** `genres.normalize(..., source="youtube")` переводит теги/маркеры
названия ролика в листья и зонтики словаря строго и без не-жанрового шума;
веса источников заданы константами.
**Touch:** изменить `core/app/genres.py`, `core/tests/test_genres.py`; создать
(при необходимости) `core/tests/test_genres_youtube.py`.
**Done when:**
- [ ] `normalize(["deep house", "official video", "shorts", "2026"], source="youtube")`
  даёт `Deep House` и `Electronic`, шум и широкие слова вроде `music` не дают жанра.
- [ ] русские и латинские алиасы поджанров из словаря находятся точным токеном/фразой;
  неизвестное слово возвращает пустые списки.
- [ ] веса/приоритет источников (`deezer`, `youtube`, `musicbrainz`) объявлены в
  `genres.SOURCE_WEIGHTS` и покрыты тестом.
- [ ] `test_genres.py` и новый тест зелёные: `.venv\Scripts\python.exe -m pytest core\tests\test_genres.py -q`.
**Verify:** `.venv\Scripts\python.exe -m pytest core\tests\test_genres.py -q` → exit 0, все тесты зелёные.
**Depends on:** —
**Risk / rollback:** новое имя `source="youtube"` в `normalize` не ломает
существующие вызовы; правка словаря вручную — покрыта тестом на шум.

## T2 — Схема v13 и хранилище per-track жанров

**Goal:** база знает сырые метаданные источников (`track_sources`) и
нормализованные жанры трека (`track_genres`), а модуль `track_genres` умеет
писать, читать, искать по листу/зонтику и пересчитывать из сырья.
**Touch:** изменить `core/app/db.py` (v13, аддитивные таблицы; учесть новые
таблицы в слиянии дублей v12), создать `core/app/track_genres.py`,
`core/tests/test_track_genres.py`, `core/tests/test_migration_v13.py`; при
необходимости поправить `core/app/tracks.py:_track_links` и тест миграции v12.
**Done when:**
- [ ] `init_db` на базе v12 поднимает `user_version = 13`, создаёт
  `track_sources`, `track_genres` (с индексом по `kind,name`) и
  `track_enrich_queue`; повторный `init_db` идемпотентен, форма свежей и
  мигрированной базы совпадает.
- [ ] `save_evidence(db, "tr_1", "youtube", meta)` пишет сырьё в `track_sources`
  и листья/зонтики с источником, весом и `is_primary` в `track_genres`.
- [ ] `genres_for_track` при наличии своих строк возвращает per-track жанры
  (несколько листьев допустимо), а при их отсутствии — `artist_genres` с
  пометкой `artist`; конфликт решается в пользу per-track (Q1).
- [ ] `tracks_with_tag(db, "leaf", "Phonk", limit)` находит треки по листу;
  `renormalize(db)` пересчитывает строки из сохранённого `payload` без сети.
- [ ] после слияния дублей v12 строки новых таблиц читаются по alias-канону.
- [ ] `test_track_genres.py` и `test_migration_v13.py` зелёные:
  `.venv\Scripts\python.exe -m pytest core\tests\test_track_genres.py core\tests\test_migration_v13.py core\tests\test_migration_v12.py -q`.
**Verify:** `.venv\Scripts\python.exe -m pytest core\tests\test_track_genres.py core\tests\test_migration_v13.py core\tests\test_migration_v12.py -q` → exit 0.
**Depends on:** T1
**Risk / rollback:** миграция только добавляет таблицы; при откате кода они
остаются неиспользуемыми. Слияние v12 обязано переносить строки, иначе
потеря жанров после alias — закрыто тестом.

## T3 — Воркер передаёт метаданные yt-dlp, сервер их сохраняет

**Goal:** после скачивания трека воркером с YouTube сервер получает
`source_meta` и сразу сохраняет сырые метаданные и нормализованные жанры
трека без дополнительного сетевого запроса.
**Touch:** изменить `worker/resolver.py`, `worker/main.py`,
`core/app/routes/api.py` (`JobResult`, `finish_job`),
`worker/tests/test_resolver.py`, `worker/tests/test_worker.py`,
`core/tests/test_jobs.py`.
**Done when:**
- [ ] `Candidate.from_ytdlp(entry)` сохраняет компактный `meta` (id/uploader/tags/
  categories/artist/track/album/release_date/webpage_url), не ломая отбор версии.
- [ ] `Worker.process` возвращает `source_meta` в отчёте задания; HitMo-ветка
  отдаёт `source_meta=None` и не падает.
- [ ] `finish_job` записывает `track_sources` и `track_genres` для YouTube-трека;
  `source_meta` с лишними ключами/слишком длинными полями/не-JSON режется
  валидатором и не ломает задание.
- [ ] тесты воркера и `test_jobs.py` зелёные:
  `.venv\Scripts\python.exe -m pytest worker\tests\test_resolver.py worker\tests\test_worker.py core\tests\test_jobs.py -q`.
**Verify:** `.venv\Scripts\python.exe -m pytest worker\tests\test_resolver.py worker\tests\test_worker.py core\tests\test_jobs.py -q` → exit 0.
**Depends on:** T2
**Risk / rollback:** старый воркер не присылает `source_meta` — поле
необязательное, трек просто доберётся фоном. В лог не попадает сырой вывод
yt-dlp и подписанные URL.

## T4 — Фоновое обогащение треков на сервере

**Goal:** сервер в фоне добирает треки из очереди пула и лайкнутые: жанр
альбома Deezer и метаданные YouTube, не блокируя пользовательские запросы;
фоновый рост `artist_tags` из MusicBrainz выключен.
**Touch:** создать `core/app/youtube_meta.py`, `core/app/enrich.py`,
`core/tests/test_youtube_meta.py`, `core/tests/test_enrich.py`; изменить
`core/app/main.py` (запуск `enrich_loop` вместо `tags_loop`) и при
необходимости `core/app/genres.py` для чтения жанра альбома.
**Done when:**
- [ ] `youtube_meta.pick_candidate` выбирает кандидата по артисту/названию/
  длительности и отклоняет караоке/минус/кавер/slowed; `fetch_meta` при
  таймауте/битом JSON/ошибке процесса возвращает `None` и не логирует сырьё.
- [ ] `enrich_one` берёт цель из `track_enrich_queue` раньше лайкнутых, пишет
  Deezer-жанр альбома (из кэша) и YouTube-evidence, обновляет `track_genres`;
  при ошибке увеличивает попытки/ставит backoff, не теряя цель.
- [ ] `enrich_loop` запускается в `main._lifespan`, уступает
  `sources.is_resolving()`, отменяется штатно; `listenbrainz.tags_loop` больше
  не стартует, существующие `artist_tags`/`artist_genres` читаются.
- [ ] TTL положительного ответа 30 дней, пустого YouTube — 7 дней, очередь
  старше 7 дней чистится; тесты не спят и не ходят в сеть.
- [ ] `test_youtube_meta.py` и `test_enrich.py` зелёные:
  `.venv\Scripts\python.exe -m pytest core\tests\test_youtube_meta.py core\tests\test_enrich.py -q`.
**Verify:** `.venv\Scripts\python.exe -m pytest core\tests\test_youtube_meta.py core\tests\test_enrich.py -q` → exit 0.
**Depends on:** T2
**Risk / rollback:** на VPS один процесс `yt-dlp` за раз и только фон;
откат — убрать задачу из lifespan, таблицы остаются. Капча/таймаут дают
backoff, а не падение сервиса.

## T5 — Per-track жанры и флаг в персональной волне

**Goal:** персональная волна раскладывает вкус и аннотацию кандидатов по
per-track жанрам (с artist-fallback) при `track_genres=1` и идёт прежним
artist-путём при `track_genres=0`; отсутствующие кандидаты ставятся в очередь
обогащения.
**Touch:** изменить `core/app/wave.py`, `core/app/routes/api.py`,
`core/app/routes/browsing.py`, `core/tests/test_wave*.py`,
`core/tests/test_wave_genres.py`; при необходимости `core/app/recommend.py`
и `core/tests/test_recommend_profile.py`.
**Done when:**
- [ ] `/rest/wave` и `/api/wave` принимают `track_genres=1|0` (дефолт `1`),
  ответ `seed.mode="history"` не меняется.
- [ ] при `1` действия пользователя с `track_id` взвешиваются per-track
  жанрами (если есть), иначе artist-жанрами; кандидат классифицируется по
  эффективным жанрам (per-track главнее artist-fallback).
- [ ] при `0` персональная волна совпадает с прежним поведением на тех же
  фикстурах (A/B-тест); квоты 80/20 и фильтры не меняются.
- [ ] кандидаты пула без жанровых данных попадают в `track_enrich_queue`, а
  запрос не ждёт YouTube.
- [ ] тесты волны зелёные:
  `.venv\Scripts\python.exe -m pytest core\tests\test_wave.py core\tests\test_wave_recommend.py core\tests\test_wave_extras.py core\tests\test_wave_genres.py core\tests\test_wave_by_track.py -q`.
**Verify:** `.venv\Scripts\python.exe -m pytest core\tests\test_wave.py core\tests\test_wave_recommend.py core\tests\test_wave_extras.py core\tests\test_wave_genres.py core\tests\test_wave_by_track.py -q` → exit 0.
**Depends on:** T2, T4
**Risk / rollback:** флаг `track_genres=0` возвращает старую логику без
деплоя; шумные per-track данные не влияют на artist-путь при выключенном флаге.

## T6 — Явная волна по зонтику (`genre`)

**Goal:** запрос волны с `genre=<зонтик>` отдаёт бесконечную волну только
этого жанрового семейства, без квот 80/20 и без добивки чужими жанрами.
**Touch:** изменить `core/app/wave.py`, `core/app/routes/api.py`,
`core/app/routes/browsing.py`; создать `core/tests/test_wave_tag.py`
(зонтичная часть).
**Done when:**
- [ ] `/rest/wave?genre=Electronic&count=50` и `/api/wave?...` возвращают
  `seed.mode="genre"`, `seed.tags=["Electronic"]`; все треки имеют эффективный
  зонтик `Electronic` (per-track или artist), дублей и двух треков артиста
  подряд нет.
- [ ] лайкнутое/сыгранное за 14 дней/дизлайки/заглушённые/`exclude`/`limit`
  работают как в волне; при нехватке пул расширяется, но чужим зонтиком не
  добивается; ошибка Deezer остаётся `CatalogError`, пустой честный ответ —
  не ошибка.
- [ ] кандидаты без жанровых данных ставятся в очередь обогащения, запрос не
  ждёт YouTube.
- [ ] тесты зелёные: `.venv\Scripts\python.exe -m pytest core\tests\test_wave_tag.py core\tests\test_wave_genres.py -q`.
**Verify:** `.venv\Scripts\python.exe -m pytest core\tests\test_wave_tag.py core\tests\test_wave_genres.py -q` → exit 0.
**Depends on:** T5
**Risk / rollback:** явный режим только аддитивен: без параметра `genre`
персональная волна и `seed`/`seed_track`/`station` не меняются.

## T7 — Явная волна по поджанру (`subgenre`)

**Goal:** запрос волны с `subgenre=<лист>` отдаёт только выбранный поджанр
(лист словаря) из треков каталога, артистов с этим листом и отфильтрованных
чартов/топов; пустой/тонкий лист честно короткий и не подменяется.
**Touch:** изменить `core/app/wave.py`, `core/app/routes/api.py`,
`core/app/routes/browsing.py`, `core/tests/test_wave_tag.py`.
**Done when:**
- [ ] `/rest/wave?subgenre=Deep%20House` и `/api/wave?...` дают
  `seed.mode="subgenre"`, `seed.tags=["Deep House"]`; в выдаче только треки с
  этим листом (per-track или artist-fallback), фильтры и `exclude` работают.
- [ ] неизвестный лист (не из `genres.LEAVES`) — ошибка валидации/пусто без
  падения; лист без данных возвращает пустой/короткий список без добора
  зонтиком или соседями (Q5=A), а кандидаты ставятся в очередь обогащения.
- [ ] никакого 20% исследования, ≤2 трека артиста, без соседей подряд.
- [ ] тесты зелёные: `.venv\Scripts\python.exe -m pytest core\tests\test_wave_tag.py -q`.
**Verify:** `.venv\Scripts\python.exe -m pytest core\tests\test_wave_tag.py -q` → exit 0.
**Depends on:** T6
**Risk / rollback:** добавление ветки `_genre_wave`; при откате убрать
параметр `subgenre`, зонтичная волна и персональная остаются.

## T8 — Главная: полка как превью жанровой волны и чипы поджанров

**Goal:** `/api/home` для каждого зонтика отдаёт полку — превью той же
явной волны по зонтику — и список `subgenres` из всех листьев этого зонтика.
**Touch:** изменить `core/app/home.py`, `core/tests/test_home.py`.
**Done when:**
- [ ] жанровая полка собирается тем же билдером, что `genre`-волна (лимит
  `GENRE_SHELF_MAX`); в ответе полки есть `subgenres` = все `LEAVES` с этим
  `LEAF_TO_UMBRELLA`, в порядке словаря.
- [ ] содержимое полки не содержит чужих зонтиков, лайкнутое/дизлайки/
  заглушённые отфильтрованы; кэш `/api/home` 6 часов работает и новые поля
  переживают `_resolve_cached_shelves`.
- [ ] тесты home и жанровой волны зелёные: `.venv\Scripts\python.exe -m pytest core\tests\test_home.py core\tests\test_wave_tag.py -q`.
**Verify:** `.venv\Scripts\python.exe -m pytest core\tests\test_home.py core\tests\test_wave_tag.py -q` → exit 0.
**Depends on:** T6
**Risk / rollback:** старые клиенты игнорируют `subgenres`; при откате полка
возвращается к прежнему сборщику.

## T9 — Клиент: транспорт и контекст волны по жанру/поджанру

**Goal:** Android/desktop-клиент умеет передать `genre`/`subgenre`/`track_genres`
в запрос волны и сохранить выбранный жанр в контексте бесконечной очереди.
**Touch:** изменить `client/shared/.../playback/PlayerApi.kt`,
`client/shared/.../core/network/SubsonicApi.kt`,
`client/shared/.../data/MusicRepository.kt`,
`client/shared/.../playback/QueueCore.kt`, `client/shared/.../data/HomeShelves.kt`,
`client/shared/.../core/model/Models.kt`, `client/shared/.../core/network/dto/HomeDtos.kt`,
тесты `HomeShelvesTest.kt`, `WaveChunkTest.kt`, `WaveQueuePolicyTest.kt`,
`PlaybackRulesTest.kt`; при необходимости `PlaybackRules.kt`.
**Done when:**
- [ ] `HomeShelfDto`/`HomeShelf` парсят `subgenres` (по умолчанию пусто);
  `HomeResponse` со старым сервером без поля работает.
- [ ] `PlaybackContext.Wave` несёт nullable `genre`/`subgenre`; `waveChunk` и
  `wave` передают их в query; `QueueCore.fetchContinuation` сохраняет их в
  каждом следующем куске; `WaveQueuePolicy`/сериализация контекста не ломаются.
- [ ] `homeShelfPlaybackContext` для `genre:*` возвращает
  `Wave(genre=shelf.genre)`, для `mood:*` — прежнюю станцию; клиентские тесты
  зелёные: `.\gradlew.bat :shared:test :desktop:test`.
- [ ] компиляция Android: `.\gradlew.bat :app:compileDebugKotlin` → exit 0.
**Verify:** `cd 02_Projects/Dmu/client; .\gradlew.bat :shared:test :desktop:test` → exit 0; `.\gradlew.bat :app:compileDebugKotlin` → exit 0.
**Depends on:** T8
**Risk / rollback:** новые поля nullable и с дефолтами; старые сборки/сервер
совместимы; откат — убрать поля и параметры, UI полок вернуть на `AllSongs`.

## T10 — Клиент: чипы поджанров на главной и запуск волны

**Goal:** на главной под жанровой полкой видны чипы поджанров; тап по
заголовку полки запускает волну зонтика, тап по чипу — волну поджанра;
пустой поджанр не запускает плеер и показывает сообщение.
**Touch:** изменить `client/sharedUi/.../ui/screens/home/HomeScreen.kt`
(и нужные i18n-строки в `client/shared/.../i18n/Strings.kt` + генератор/ключи
по правилам репо), `client/shared/.../data/MusicRepository.kt`; тесты
`HomeShelvesTest.kt` и/или новый UI-тест логики.
**Done when:**
- [ ] чипы рисуются под каждой `genre:*` полкой из `shelf.subgenres`;
  тап по заголовку/треку полки играет с `context=Wave(genre=...)`.
- [ ] тап по чипу делает свежий `waveChunk(subgenre=...)`; при непустом
  ответе стартует `PlaybackContext.Wave(subgenre=...)` с подписью листа; при
  пустом — плеер не трогается, показывается короткое сообщение.
- [ ] `:shared:test`/`:desktop:test` зелёные и Android-компиляция проходит;
  ручной smoke на десктопе: на главной видны чипы, тап по чипу играет волну,
  дозаправка не уходит из поджанра; пустой ответ показывает сообщение.
**Verify:** `cd 02_Projects/Dmu/client; .\gradlew.bat :shared:test :desktop:test :app:compileDebugKotlin` → exit 0; ручной smoke по списку выше.
**Depends on:** T9
**Risk / rollback:** UI полок не трогает другие типы полок (новинки/станция/
чарты); откат — скрыть чипы, оставить запуск волны по заголовку.

## T11 — Пилотный переключатель жанров в настройках клиента

**Goal:** пользователь может включить/выключить per-track режим персональной
волны в настройках Android и desktop и сравнить его со старым artist-режимом;
флаг уходит на сервер как `track_genres=1|0`.
**Touch:** создать порт в `client/shared/.../data/SharedPorts.kt`;
изменить `client/app/.../data/SettingsRepository.kt`,
`client/app/.../ui/screens/servers/ServersScreen.kt`,
`client/desktop/.../DesktopPorts.kt`, `client/desktop/.../DesktopSettings.kt`,
`client/shared/.../data/MusicRepository.kt`, i18n-строки; тесты
`WaveChunkTest.kt`/новый тест порта.
**Done when:**
- [ ] в настройках Android и desktop есть переключатель «Жанры по трекам»
  (DataStore/DesktopPrefs, дефолт `true`); изменение сохраняется между
  запусками.
- [ ] `MusicRepository.wave` и `waveChunk` передают `track_genres=true|false`
  из настройки; при `false` на сервере персональная волна идёт старым путём
  (проверено серверным тестом T5 и клиентским тестом параметра).
- [ ] клиентские тесты и компиляция Android зелёные; ручной smoke: переключить
  тумблер, обновить волну, убедиться, что запрос уходит с нужным параметром
  (лог/тест), что продолжение волны сохраняет режим до следующего refresh.
**Verify:** `cd 02_Projects/Dmu/client; .\gradlew.bat :shared:test :desktop:test :app:compileDebugKotlin` → exit 0; ручной smoke переключателя.
**Depends on:** T5, T9
**Risk / rollback:** тумблер — мягкий откат без деплоя; после пилота он
убирается из UI, дефолт остаётся `true`, параметр продолжает приниматься.

## T12 — Discovery этапа B: поведенческая графа YouTube

**Goal:** волна добирает кандидатов из поведения YouTube — Mix/радио по
трекам с сохранённым видео-id и поиск по запросу поджанра — с резолвом в
Deezer, кэшем и без блокировки пользовательского запроса.
**Touch:** создать `core/app/discovery.py`, `core/tests/test_discovery.py`;
изменить `core/app/enrich.py` (если нужен общий вызов yt-dlp),
`core/app/wave.py` (добор пула при нехватке кандидатов), при необходимости
`core/app/catalog.py`/`core/app/routes/*` для резолва имён.
**Done when:**
- [ ] `discovery.related_for_track` получает Mix/радио по сохранённому в
  `track_sources` `ref`/payload видео-id (или фоновым поиском, если его нет),
  `discovery.search_tag` — выдачу по запросу «<лист> mix»; оба возвращают
  имена артист+название и кэшируются в `catalog_cache` с TTL 7 дней.
- [ ] результаты резолвятся через поиск Deezer и аннотируются листом/зонтиком;
  в пул попадают только совпавшие с выбранным листом/зонтиком кандидаты;
  ошибки YouTube/Deezer не роняют волну, запрос не ждёт discovery (добор
  фоном).
- [ ] в тестах подменены `yt-dlp`/Deezer: Mix-ответ, пустой/битый ответ,
  кэш-хит без сети, резолв имён, фильтр листа; `pytest` зелёный:
  `.venv\Scripts\python.exe -m pytest core\tests\test_discovery.py core\tests\test_wave_tag.py -q`.
**Verify:** `.venv\Scripts\python.exe -m pytest core\tests\test_discovery.py core\tests\test_wave_tag.py -q` → exit 0.
**Depends on:** T4, T7
**Risk / rollback:** discovery — только фоновый добор; отключение модуля
возвращает пул к Deezer/ListenBrainz, кэш не мешает. Лимит одной yt-dlp
команды за раз, капча → backoff.

## T13 — Финальная приёмка, полный прогон и решение

**Goal:** весь набор серверных, воркерных и клиентских тестов зелёный,
ручной smoke пройден, решение зафиксировано в журнале.
**Touch:** изменить `decisions.md` (решение о per-track жанрах и источнике
метаданных), при необходимости `README.md`/`STATUS.md`; проверить все файлы
из T1–T12.
**Done when:**
- [ ] полный набор: `pwsh -File scripts/test.ps1` → exit 0; клиент:
  `cd 02_Projects/Dmu/client; .\gradlew.bat :shared:test :desktop:test :app:compileDebugKotlin`
  → exit 0.
- [ ] ручной smoke на десктопе и телефоне: после лайка YouTube-трека в
  `track_sources`/`track_genres` появились данные; на главной видны чипы
  поджанров; тап по зонтику и листу играет волну только выбранного уровня;
  дозаправка держит жанр; пустой лист показывает сообщение; переключатель в
  настройках переключает персональную волну и её продолжение не ломает.
- [ ] в `decisions.md` записано: канон Deezer, per-track слой, источники и
  приоритеты, пилотный переключатель и условие его снятия.
**Verify:** `pwsh -File scripts/test.ps1` → exit 0; `cd 02_Projects/Dmu/client; .\gradlew.bat :shared:test :desktop:test :app:compileDebugKotlin` → exit 0; ручной smoke по чек-листу выше.
**Depends on:** T1–T12
**Risk / rollback:** откат — предыдущий релиз кода; таблицы v13 аддитивны и
не мешают; переключатель можно выключить без деплоя.
