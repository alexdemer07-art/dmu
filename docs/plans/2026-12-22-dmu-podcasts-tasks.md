# Подкасты в Dmu — tasks

Дизайн: [2026-12-22-dmu-podcasts-design.md](2026-12-22-dmu-podcasts-design.md).

### T1 — Разобрать русскоязычный RSS подкаста

**Goal:** чистая функция превращает RSS/iTunes-ленту в шоу и список выпусков и отсекает
не-русские ленты по правилу Q7.
**Touch:** create `core/app/podcast_rss.py`, `core/tests/test_podcast_rss.py`,
`core/tests/fixtures/podcasts/*`.
**Done when:**
- [ ] `parse_feed` разбирает RSS 2.0 + `itunes:*`: шоу (title/author/description/language/cover),
      выпуски (guid, title, description, pub date, duration, audio_url, mime, size, cover),
      пропускает видео-enclosure, обрезает описания и ограничивает список 500 выпусками;
- [ ] `itunes:duration` понимает `HH:MM:SS`, `MM:SS` и секунды; отсутствие — `None` без падения;
- [ ] `is_russian_feed` принимает `ru`, `ru-RU`, `russian`; без тега — только если кириллица
      есть и в названии, и в описании; отклоняет `en`, `uk` и латиницу без тега;
- [ ] `stable_episode_id` одинаков для одного `guid`/`audio_url` при повторном разборе;
- [ ] `test_podcast_rss.py` зелёный.
**Verify:** `cd 02_Projects/Dmu; .\.venv\Scripts\python.exe -m pytest core/tests/test_podcast_rss.py -q` → exit 0.
**Depends on:** —
**Risk / rollback:** парсер чистый и без сети; при смене формата RSS правится только модуль и фикстуры.

### T2 — Поднять схему БД v16 с таблицами подкастов

**Goal:** `init_db` на базе v15 создаёт таблицы шоу, выпусков, избранного и прогресса; свежая
и мигрированная схемы совпадают.
**Touch:** modify `core/app/db.py`, create `core/tests/test_migration_v16.py`.
**Done when:**
- [ ] `SCHEMA_VERSION = 16`; `podcast_shows`, `podcast_episodes`, `podcast_favorites`,
      `podcast_progress` и их индексы есть в `SCHEMA` и в `MIGRATIONS[16]` из тех же DDL-строк;
- [ ] `PRAGMA table_info`/индексы свежей базы и базы после v15→v16 совпадают;
- [ ] повторный `init_db` идемпотентен; существующие `likes`, `stats_daily`, `users` не тронуты;
- [ ] `test_migration_v16.py` зелёный.
**Verify:** `cd 02_Projects/Dmu; .\.venv\Scripts\python.exe -m pytest core/tests/test_migration_v16.py -q` → exit 0.
**Depends on:** —
**Risk / rollback:** миграция аддитивная; откат кода не ломает базу, полный откат — из бэкапа.

### T3 — Отдавать поиск и полки русских подкастов из Apple

**Goal:** через API можно искать подкасты по всему русскому каталогу Apple и видеть полки
«Топ России» и жанровые; ответы кэшируются и переживают ошибки Apple.
**Touch:** create `core/app/podcasts.py`, `core/app/routes/podcasts.py`; modify `core/app/main.py`
(роутер); create/modify `core/tests/test_podcasts.py`, `core/tests/test_podcast_routes.py`.
**Done when:**
- [ ] `GET /api/podcasts/search?q=` ходит в Apple Search с `media=podcast&entity=podcast&country=ru&lang=ru`,
      кэширует ответ в `catalog_cache` (TTL 10 минут) и upsert-ит шоу в `podcast_shows`;
- [ ] `GET /api/podcasts/home` отдаёт полку «Топ России» (RSS-чарты Apple) и жанровые полки
      (genre-поиск с фильтром по `genreId`), кэш 6–12 часов; запросы Apple ограничены лимитером;
- [ ] `lookup_feed` добирает `feed_url` по `apple_id` с кэшем 7 дней;
- [ ] при 429/таймауте Apple отдаётся последний кэш, без кэша — `status=failed`, не пустые полки;
- [ ] все `/api/podcasts/*` требуют auth; ошибки Apple не логируют секреты;
- [ ] `test_podcasts.py` и `test_podcast_routes.py` зелёные (HTTP подменён фикстурами).
**Verify:** `cd 02_Projects/Dmu; .\.venv\Scripts\python.exe -m pytest core/tests/test_podcasts.py core/tests/test_podcast_routes.py -q` → exit 0.
**Depends on:** T2.
**Risk / rollback:** Apple — чужой API; кэш и лимитер; подкасты можно скрыть роутером без влияния на музыку.

### T4 — Открывать карточку шоу с RSS-выпусками и обложкой

**Goal:** `GET /api/podcasts/{id}` по ленте отдаёт описание, русскоязычность и все выпуски от
свежих к старым; обложка отдаётся через серверный кэш.
**Touch:** modify `core/app/podcasts.py`, `core/app/routes/podcasts.py`,
`core/tests/test_podcasts.py`, `core/tests/test_podcast_routes.py`.
**Done when:**
- [ ] при открытии шоу без `feed_url` вызывается lookup, лента тянется с `ETag`/`Last-Modified`,
      таймаутом, лимитом 5 МБ и максимум 3 редиректами;
- [ ] `parse_feed` → `is_russian_feed` → upsert шоу и выпусков; не-ru шоу получает
      `rejected_lang=1`, выпуски не пишутся, API возвращает понятный отказ;
- [ ] ошибка ленты/битый XML оставляет старые выпуски и `last_error`, не стирает прогресс;
- [ ] `GET /api/podcasts/{show_id}` отдаёт шоу, описание, `is_favorite`, выпуски с `played`/
      `in_progress` и `is_favorite` только по `user_id` из сессии;
- [ ] `GET /api/podcasts/{show_id}/cover` берёт URL только из БД и кэширует через
      `covers.get_or_fetch`; произвольный URL не проксируется;
- [ ] тесты зелёные.
**Verify:** `cd 02_Projects/Dmu; .\.venv\Scripts\python.exe -m pytest core/tests/test_podcasts.py core/tests/test_podcast_routes.py -q` → exit 0.
**Depends on:** T1, T2, T3.
**Risk / rollback:** кэш старой ленты сохраняет работоспособность; шоу и выпуски лежат отдельно от музыки.

### T5 — Лайк шоу как подписка, «Новые выпуски» и фоновое обновление

**Goal:** пользователь лайкает/снимает лайк шоу и видит в «Избранном» новые непрослушанные
выпуски избранных шоу; фоновый цикл обновляет только нужные ленты.
**Touch:** modify `core/app/podcasts.py`, `core/app/routes/podcasts.py`, `core/app/main.py`
(refresh loop в lifespan), `core/tests/test_podcasts.py`, `core/tests/test_podcast_routes.py`.
**Done when:**
- [ ] `POST /api/podcasts/{id}/favorite` `{favorite: true|false}` пишет/удаляет
      `podcast_favorites`, идемпотентен, изолирован по пользователю; cookie-запрос без
      `X-DMU-CSRF` получает 403, Bearer проходит;
- [ ] `GET /api/podcasts/favorites` отдаёт `new_episodes` — непрослушанные (<95%) выпуски
      избранных шоу, свежие сверху, лимит 30, плюс `shows`; прослушанный выпуск из блока уходит;
- [ ] `podcast_refresh_loop` обновляет ленты шоу из избранного (любой пользователь), не более
      2 параллельно, ошибки с backoff, корректно отменяется при остановке приложения;
- [ ] подкасточные данные не появляются в `/api/likes`, `getStarred2`, `/api/stats/me`,
      `/api/wave`, `/api/search`;
- [ ] тесты зелёные (цикл проверен с подменой времени/HTTP).
**Verify:** `cd 02_Projects/Dmu; .\.venv\Scripts\python.exe -m pytest core/tests/test_podcasts.py core/tests/test_podcast_routes.py -q` → exit 0.
**Depends on:** T4.
**Risk / rollback:** фоновый цикл изолирован, его отключение не ломает карточки; таблицы личные.

### T6 — Сохранять прогресс и собирать «Дослушать»

**Goal:** плеер/клиент отправляет позицию выпуска, сервер считает «Прослушано» при ≥95% и
отдаёт список начатых выпусков для вкладки «Дослушать».
**Touch:** modify `core/app/podcasts.py`, `core/app/routes/podcasts.py`,
`core/tests/test_podcasts.py`, `core/tests/test_podcast_routes.py`.
**Done when:**
- [ ] `POST /api/podcasts/progress` `{episode_id, position_ms, duration_ms}` валидирует выпуск
      и пользователя, зажимает значения в `[0, duration_ms]`, пишет `position_ms`/`duration_ms`/
      `updated_at`; ошибки записи не ломают ответ;
- [ ] `played` = `position_ms * 100 >= duration_ms * 95` при `duration_ms > 0`; ровно 95% —
      прослушано, 94.99% — ещё в процессе; ответ содержит `played`/`in_progress`;
- [ ] `GET /api/podcasts/continue` отдаёт выпуски любого шоу с `0 < position < 95%`,
      отсортированные по `updated_at DESC` (лимит 100), изолированно по пользователю;
- [ ] прогресс переживает повторный `refresh_show` и не удаляется при пропаже выпуска из ленты;
- [ ] тесты зелёные.
**Verify:** `cd 02_Projects/Dmu; .\.venv\Scripts\python.exe -m pytest core/tests/test_podcasts.py core/tests/test_podcast_routes.py -q` → exit 0.
**Depends on:** T4.
**Risk / rollback:** last-write-wins по `(user_id, episode_id)`; таблица `podcast_progress`
аддитивна, музыкальные `listens`/`plays`/`stats_*` не затрагиваются.

### T7 — Отдавать звук подкаста: 302 и прокси-фолбэк

**Goal:** `GET /api/podcasts/episodes/{id}/stream` по умолчанию отдаёт 302 на enclosure URL,
а с `proxy=1` — стримит аудио с `Range` через VPS, не записывая файл на диск.
**Touch:** modify `core/app/routes/podcasts.py`, `core/app/podcasts.py`,
`core/tests/test_podcast_routes.py`.
**Done when:**
- [ ] с `fallback=1` без `proxy=1` возвращается 302 на сохранённый `audio_url` после проверки
      https/публичного хоста;
- [ ] с `proxy=1` поток идёт через `httpx` с пробросом `Range` и заголовков
      `content-type`/`content-length`/`content-range`/`accept-ranges`/`etag`/`last-modified`;
- [ ] http, loopback/private IP, чужой редирект, более 3 редиректов отклоняются; аудиофайлы
      в `data/`/tmp не появляются;
- [ ] 403/404/410 источника отдаются как ошибка, а не как поток;
- [ ] запрос без входа получает отказ; тесты зелёные.
**Verify:** `cd 02_Projects/Dmu; .\.venv\Scripts\python.exe -m pytest core/tests/test_podcast_routes.py -q` → exit 0.
**Depends on:** T4.
**Risk / rollback:** прокси включается только фолбэком; 302 уводит трафик мимо VPS; при
проблеме роут можно перевести только на прокси.

### T8 — Дать KMP-клиенту DTO, API и репозиторий подкастов

**Goal:** `shared`-слой клиента умеет получать полки, поиск, карточку, избранное, «Дослушать»,
сохранять прогресс и лайк шоу, а также строить URL обложки/потока подкаста с фолбэком.
**Touch:** create `client/shared/src/main/kotlin/com/ozgen/navicloud/core/network/dto/PodcastDtos.kt`,
`client/shared/src/main/kotlin/com/ozgen/navicloud/data/PodcastRepository.kt`,
`client/shared/src/main/kotlin/com/ozgen/navicloud/core/model/PodcastModels.kt`; modify
`core/network/DmuApi.kt`, `data/SharedPorts.kt`/DI-контейнер; create client tests.
**Done when:**
- [ ] Retrofit-методы покрывают `/api/podcasts/home`, `/search`, `/{id}`, `/{id}/favorite`,
      `/favorites`, `/continue`, `/progress`;
- [ ] DTO с дефолтами разбирают ответы со старыми/пустыми полями и превращают `status=failed`
      в понятное исключение;
- [ ] `PodcastRepository` маппит доменные модели и кэширует списки с TTL через существующий
      `cached(...)`, офлайн отдаёт последний кэш;
- [ ] `podcastStreamUrl(episodeId, proxy=false)` строит авторизованный URL
      `/api/podcasts/episodes/{id}/stream?...&fallback=1` (+ `proxy=1`), `podcastCoverUrl` —
      `/api/podcasts/{showId}/cover`; URL собираются через `buildUrl`, не ручной склейкой;
- [ ] `:shared:test` зелёный.
**Verify:** `cd 02_Projects/Dmu/client; .\gradlew.bat :shared:test` → exit 0.
**Depends on:** T3, T4, T5, T6, T7 (контракты).
**Risk / rollback:** старый сервер даёт 404 → экран ошибки; слой аддитивный, музыкальные вызовы
не меняются.

### T9 — Заложить правила и порты воспроизведения подкастов в shared

**Goal:** в общем модуле есть тестируемые правила подкастов: очередь шоу с заворотом, resume,
порог 95%, скорость 0.5–2.0, троттлинг прогресса и guard-ы от музыки/загрузок.
**Touch:** modify `client/shared/.../playback/PlayerApi.kt`, `PlayerPorts.kt`,
`PlaybackRules.kt`, `PlaybackContext`-потребители, `data/LikeDownloads.kt`,
`playback/QueueSyncManager.kt`, `playback/ListenMeter.kt`; create
`client/shared/.../playback/PodcastPlayback.kt` и тесты в `shared/src/test/...`.
**Done when:**
- [ ] `PlaybackContext.Podcast(showId)` сериализуется; `isPodcastId(id)` отличает `pe_`/`pd_`;
- [ ] чистые функции: `podcastEpisodeToSong`, очередь всех выпусков шоу (свежие сверху),
      `next/prev` с заворотом в обе стороны, `resumePositionMs` (1–94% → позиция, иначе 0),
      `isPlayed` (`position*100 >= duration*95`, 0/нет длительности → false), шаги скорости
      0.5–2.0 с шагом 0.25 и clamp;
- [ ] `PlayerPorts` получает `reportPodcastProgress(episodeId, positionMs, durationMs)`;
      троттлинг (раз в 15 с + pause/seek/switch/end) — чистая функция с инъекцией часов;
- [ ] `LikeDownloads`, `QueueSyncManager`, `ListenMeter` и музыкальные пути игнорируют `pe_`/
      `pd_` (подкасты не скачиваются автоматически и не попадают в `/api/listens`/статистику);
- [ ] `:shared:test` зелёный, включая границы 95%, 0, заворот и скорость.
**Verify:** `cd 02_Projects/Dmu/client; .\gradlew.bat :shared:test` → exit 0.
**Depends on:** T8.
**Risk / rollback:** правила изолированы в shared и покрыты тестами; при откате новые поля/типы
не ломают музыкальные контексты.

### T10 — Внедрить подкасты в десктопный плеер (libmpv)

**Goal:** Windows-клиент играет подкаст из очереди шоу: автопереход с заворотом, продолжение с
позиции, прогресс на сервер, скорость 0.5–2.0, фолбэк на `proxy=1` и стоп с ошибкой для
«Повторить».
**Touch:** modify `client/desktop/.../desktop/MpvPlayerController.kt`, движок libmpv-обёртку,
`DesktopSettings.kt`/DI, тесты `client/desktop/src/test/...`.
**Done when:**
- [ ] воспроизведение выпуска берёт podcast stream URL; при сетевой ошибке первого URL один
      раз повторяет тот же выпуск с `proxy=1` через отдельный флаг подкастов, не меняя
      музыкальный `streamProxyFallback`;
- [ ] если и прокси не открылся, плеер остаётся на этом выпуске в состоянии ошибки (для кнопки
      «Повторить»), а не перескакивает; ручные next/prev работают;
- [ ] для `PlaybackContext.Podcast` естественный конец и next/prev заворачивают по кругу в обе
      стороны; следующий выпуск стартует с сохранённой позиции 1–94% или с 0;
- [ ] позиция уходит в `/api/podcasts/progress` раз в ~15 с и на событиях, не в `/api/listens`;
- [ ] `setSpeed` доводится до libmpv только для подкастов, при запуске приложения и переходе на
      музыку скорость — 1.0; музыка не ускоряется;
- [ ] desktop-тесты и `:desktop:compileKotlin` зелёные.
**Verify:** `cd 02_Projects/Dmu/client; .\gradlew.bat :desktop:test :desktop:compileKotlin` → exit 0.
**Depends on:** T9.
**Risk / rollback:** изменения ограничены podcast-контекстом и отдельным флагом прокси;
откат — убрать podcast-ветки, музыкальный путь остаётся прежним.

### T11 — Внедрить подкасты в Android-плеер (Media3)

**Goal:** Android-клиент делает то же, что десктоп: очередь шоу с заворотом, resume, прогресс,
скорость, `proxy=1`-фолбэк и стоп с ошибкой для «Повторить».
**Touch:** modify `client/app/.../playback/PlayerController.kt`, `PlaybackService.kt`,
`StreamCache.kt`/`MediaItemExt.kt` при необходимости, DI; тесты, где есть чистая логика.
**Done when:**
- [ ] подкаст-выпуск играет через podcast stream URL; ошибка прямого CDN → один повтор с
      `proxy=1` без переключения музыкального флага; при отказе и прокси — остановка на
      выпуске и состояние ошибки для UI, без автопропуска;
- [ ] `PlaybackContext.Podcast` даёт автопереход и next/prev с заворотом в обе стороны;
      следующий выпуск стартует с 1–94% позиции или с 0;
- [ ] `reportPodcastProgress` уходит в `/api/podcasts/progress`, музыкальные `listens`/
      `scrobble` не вызываются для `pe_`;
- [ ] скорость 0.5–2.0 через `PlaybackParameters` только для подкастов; при запуске и переходе
      на музыку — 1.0;
- [ ] `:app:compileDebugKotlin` и `:shared:test` зелёные.
**Verify:** `cd 02_Projects/Dmu/client; .\gradlew.bat :shared:test :app:compileDebugKotlin` → exit 0.
**Depends on:** T9.
**Risk / rollback:** podcast-ветки изолированы `PlaybackContext.Podcast`; при проблеме серверную
фичу можно скрыть, музыка не затронута.

### T12 — Сделать раздел «Подкасты» с тремя вкладками и карточкой шоу

**Goal:** в KMP-клиентах Android/Windows появилась вкладка «Подкасты» с полками и поиском,
«Избранным» с «Новыми выпусками» и «Дослушать», а плитка шоу открывает карточку с описанием,
лайком и выпусками.
**Touch:** create `client/sharedUi/.../ui/screens/podcasts/PodcastsScreen.kt`,
`PodcastShowScreen.kt`, ViewModels; modify `NaviCloudRoot.kt` (корневая вкладка `podcasts`,
маршруты `podcasts` и `podcast/{id}`), `client/shared/src/main/i18n/{keys,en,tr,de,ru}.json`,
компоненты плиток при необходимости.
**Done when:**
- [ ] корневая вкладка «Подкасты» стоит между «Волной» и «Библиотекой»; внутри три подвкладки:
      «Подкасты» (поиск + полки), «Избранное» (сверху «Новые выпуски» — последние 30
      непрослушанных избранных шоу, ниже плитки избранных шоу), «Дослушать» (1–94%, по
      последнему прослушиванию);
- [ ] плитка = шоу; тап открывает карточку: обложка, автор, описание (если пришло), кнопка
      лайка/снятия (меняет сервер и обновляет вкладки), список выпусков от свежих к старым;
- [ ] у выпуска виден индикатор «Прослушано» при ≥95%, полоса прогресса при 1–94%, иначе
      пусто; тап запускает очередь шоу с выбранного выпуска (с resume-позицией);
- [ ] есть состояния загрузки, ошибки с «Повторить», пустых данных и pull-to-refresh/обновления;
- [ ] строки локализованы в ru/en/tr/de; `:shared:test`, `:desktop:compileKotlin` и
      `:app:compileDebugKotlin` зелёные.
**Verify:** `cd 02_Projects/Dmu/client; .\gradlew.bat :shared:test :desktop:compileKotlin :app:compileDebugKotlin` → exit 0; ручной smoke в Windows-клиенте: вкладка «Подкасты» → поиск → карточка → лайк → «Избранное»/«Новые выпуски»/«Дослушать».
**Depends on:** T8, T9, T10, T11.
**Risk / rollback:** новый раздел изолирован маршрутом; откат — убрать вкладку и маршруты, музыкальные экраны не меняются.

### T13 — Дать плееру подкастов скорость и экран ошибки с «Повторить»

**Goal:** в плеере подкаста можно выбрать скорость 0.5–2.0 шагом 0.25, а при неудачном
воспроизведении виден экран ошибки с кнопкой «Повторить»; музыка скорость не меняет.
**Touch:** modify `client/sharedUi/.../ui/player/PlayerSheet.kt` (контрол скорости и баннер
ошибки только для `PlaybackContext.Podcast`), `AppViewModel`/player state для ошибки и
повтора, Android/desktop контроллеры (проброс `retryPodcast()`), i18n-строки; тесты на
состояние/правила.
**Done when:**
- [ ] для подкаста в плеере виден выбор скорости 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0;
      при запуске приложения скорость 1.0, при переходе на музыку — 1.0;
- [ ] при ошибке и прямого, и прокси-потока плеер не пропускает выпуск сам: показана ошибка
      с кнопкой «Повторить»; кнопка повторяет загрузку того же выпуска (с учётом прокси), ручные
      next/prev доступны;
- [ ] прогресс и статус «Прослушано» обновляются в UI после возврата из плеера, «Дослушать»
      показывает начатые выпуски, «Новые выпуски» убирают дослушанные;
- [ ] ручной smoke на Windows и Android: скорость 1.5×/2× реально меняет темп подкаста,
      музыка играет 1×; искусственно недоступный выпуск показывает «Повторить», не перескакивает;
- [ ] `:shared:test`, `:desktop:test`, `:desktop:compileKotlin`, `:app:compileDebugKotlin` зелёные.
**Verify:** `cd 02_Projects/Dmu/client; .\gradlew.bat :shared:test :desktop:test :desktop:compileKotlin :app:compileDebugKotlin` → exit 0; ручной smoke по чеклисту выше на обеих платформах.
**Depends on:** T12.
**Risk / rollback:** контролы и баннер показываются только в podcast-контексте; откат — скрыть
контрол/баннер, плеер музыки не меняется.

### T14 — Прогнать полный набор, обновить документацию и выкатить

**Goal:** все наборы тестов зелёные, документация отражает схему v16 и раздел «Подкасты»,
сервер и клиенты выкачены и проверены на реальном сервисе.
**Touch:** modify `README.md`, `STATUS.md`, `HANDOFF.md`, `core/README.md`,
`docs/plans/README.md`; commit/push; deploy `dmu-core` на VPS; сборка и публикация
APK/Windows.
**Done when:**
- [ ] `pwsh -File 02_Projects/Dmu/scripts/test.ps1` зелёный и печатает число тестов;
- [ ] `cd 02_Projects/Dmu/client; .\gradlew.bat :shared:test :desktop:test` зелёный;
- [ ] на проде применяется схема v16; `/api/podcasts/home` и `/api/podcasts/search?q=...`
      отвечают `status=ok` на `https://music.demerdxbx.ru`;
- [ ] APK и Windows-клиент собраны/опубликованы; ручной smoke полного сценария подкастов на
      реальном сервере: поиск/полки → карточка → лайк → «Избранное»/«Новые выпуски» →
      воспроизведение/перемотка/скорость → прогресс/«Прослушано» → «Дослушать» →
      автопереход с заворотом → ошибка и «Повторить» → подкасты не скачались при включённом
      автоскачивании музыки;
- [ ] изменения закоммичены и запушены.
**Verify:** команды выше + `curl`/smoke против `music.demerdxbx.ru` → `status=ok`; ручной smoke на Android/Windows.
**Depends on:** T1–T13.
**Risk / rollback:** деплой — обычный рестарт systemd; миграция v16 аддитивна, откат кода не
ломает БД; перед миграцией снять бэкап базы, при откате — из бэкапа.
