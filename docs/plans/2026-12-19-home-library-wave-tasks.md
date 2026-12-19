# Библиотека, Главная и Волна — tasks

Дизайн: [2026-12-19-home-library-wave-design.md](2026-12-19-home-library-wave-design.md)

Порядок: клиентские мелкие слайсы (T1–T3) → сервер (T4–T8) → клиентские экраны (T9–T11) → финальный прогон (T12).
Все команды выполняются из `02_Projects/Dmu`, если не сказано иное. Клиент — отдельный git-репозиторий `client`.

### T1 — «Любимое» играет только любимое (`PlaybackContext.Favorites`)

**Goal:** тап или шаффл во вкладке «Любимое» кладёт в очередь весь список избранного, а endless-дозаправка продолжает/зацикливает только избранное, а не `randomSongs`.
**Touch:**
- modify: `client/shared/src/main/kotlin/com/ozgen/navicloud/playback/PlayerApi.kt`, `.../QueueCore.kt`, `.../PlayerPorts.kt` (если нужно расширить контракт), `client/sharedUi/.../screens/library/LibraryScreen.kt`, `client/app/.../playback/PlayerController.kt`, `client/desktop/.../MpvPlayerController.kt`
- test: `client/shared/src/test/kotlin/com/ozgen/navicloud/playback/FavoritesContinuationTest.kt` (новый), `PlaybackRulesTest.kt`, `client/desktop/src/test/.../PlaybackContinuityTest.kt`

**Done when:**
- [x] `PlaybackContext.Favorites` (`@Serializable data object`) добавлен; remote/RcMapping сериализует его без падений.
- [x] Тап по треку в «Любимое» ставит в очередь весь плоский список (с учётом активного поиска), старт с нажатого, независимо от группировки по альбомам; `contextLabel = libraryTabFavorites`.
- [x] `shuffleAll` на «Любимое» использует `Favorites` (порядок даёт shuffleMode плеера, без `favs.shuffled()`).
- [x] `QueueCore.fetchContinuation(Favorites, chunk, excludeIds)`: возвращает избранные не из `excludeIds`; при исчерпании — снова с начала списка; пустые лайки → пусто; offline не ходит в сеть.
- [x] Android/desktop endless-дозаправка для `Favorites` добавляет ответ без повторного фильтра по id и проверяет, что контекст всё ещё `Favorites`; для остальных контекстов поведение не изменилось.
- [x] При выключенном endless queue просто заканчивается (тест/смоук).
- [x] `FavoritesContinuationTest` и `PlaybackRulesTest` зелёные.

**Verify:** `client\gradlew.bat :shared:test :desktop:test :app:compileDebugKotlin :desktop:compileKotlin --console=plain` → BUILD SUCCESSFUL, все тесты зелёные (0 failed).
**Depends on:** —
**Risk / rollback:** дубли id в очереди — легальны (`uid` свой), но проверить сохранение/восстановление/удаление по uid и remote; откат — убрать ветку `Favorites` из `QueueCore` и вернуть `playSongs` контекст.

### T2 — Волна без «Микса дня» и с автозапуском

**Goal:** на экране «Волна» нет карточки микса; вход на вкладку сам запускает личную волну, кроме уже играющей волны и ручной паузы; личная волна стартует с пустым `PlaybackContext.Wave()`.
**Touch:**
- modify: `client/sharedUi/.../screens/wave/WaveScreen.kt`, `client/sharedUi/.../components/ForYouCards.kt`, `client/shared/src/main/kotlin/com/ozgen/navicloud/data/MusicRepository.kt`, `client/shared/src/main/i18n/{ru,en,tr,de}.json`, `keys.json`
- test: `client/shared/src/test/...` (чистая функция решения об автозапуске, например `WaveAutoStartTest.kt`)

**Done when:**
- [x] `WaveUiState`/`WaveViewModel` без `mix*`, `loadMix`, `playMix`; в UI нет `MixHeroCard`/`MixHeroStrip`; `homeMixTitle` и мёртвые домашние ключи удалены из 4 локалей и `keys.json` (сборка `:shared` проверяет паритет ключей).
- [x] Из `MusicRepository` удалены `naviCloudMix`, `materializeNaviCloudMix`, `naviCloudMixPlaylistId`, `saveMixState`, `forYouSeeds`, `similarArtistShelf`, `radioArtists`, `rediscoverAlbums`, `artistRadio`, `NAVICLOUD_MIX_NAME`, `MixState`, `DailyMix`; дневной кэш `foryou:wave` волны сохранён.
- [x] `WaveViewModel.play()` для личной волны передаёт `PlaybackContext.Wave()` (без `songs[start].artistId`); кнопка Play на hero работает.
- [x] Автозапуск: после загрузки непустой волны, если `currentContext !is Wave` (или `currentTrack == null`), один раз стартует `play(0)`; если контекст `Wave` — no-op; повторные recomposition не перезапускают; пустая/ошибочная волна не стартует.
- [x] `:shared:test` зелёный, сборка Android/desktop компилируется.

**Verify:** `client\gradlew.bat :shared:test :app:compileDebugKotlin :desktop:compileKotlin --console=plain` → BUILD SUCCESSFUL; ручной smoke: открыть «Волну» → играет сразу; уйти на «Главную» и вернуться при играющей волне → не перезапускает; поставить паузу, уйти-вернуться → остаётся на паузе; микса на экране нет.
**Depends on:** —
**Risk / rollback:** автозапуск может перебить другое воспроизведение — это согласовано; флаг `autoStartDone` живёт в VM экрана; откат — вернуть блок микса/старый `play()`.

### T3 — Сервер удаляет старый плейлист «Микс дня»

**Goal:** строки плейлистов с именем `NaviCloud Mix` удаляются на старте сервера; другие плейлисты не трогаются.
**Touch:**
- modify: `core/app/db.py` (helper `prune_legacy_mix_playlists(conn)` или в `main.py` на старте), `core/app/main.py`
- test: `core/tests/test_legacy_mix_cleanup.py` (новый)

**Done when:**
- [x] На старте (lifespan) идемпотентно выполняется `DELETE FROM playlists WHERE name = 'NaviCloud Mix'` (items уходят каскадом).
- [x] Тест: плейлист с этим именем удаляется вместе с items; плейлист с другим именем и его items остаются; повторный запуск не падает.
- [x] Тест зелёный.

**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_legacy_mix_cleanup.py -q` → passed.
**Depends on:** —
**Risk / rollback:** удаляются только строки с точным именем; бэкап БД перед деплоем штатный; откат — убрать вызов (данные уже удалены безвозвратно только для этого имени).

### T4 — Дневные снимки чартов мира и РФ (`charts.py`)

**Goal:** `meta` хранит дневные снимки `chart_world` и `chart_russia`; РФ-чарт резолвится из публичного Apple Music RSS (чарт России; Яндекс-API с VPS отдаёт 451) в Deezer; планировщик обновляет снимки в 00:00 МСК, при старте догоняет пропущенный день; `/api/home` сможет читать их без сети.
**Touch:**
- create: `core/app/charts.py`
- modify: `core/app/main.py` (запуск фонового цикла в lifespan + отмена)
- test: `core/tests/test_charts.py` (новый)

**Done when:**
- [x] `charts.read_chart(db, "world"|"russia") -> list[dict]` читает `meta` (`chart_world`/`chart_russia`), битый/отсутствующий JSON → `[]`.
- [x] `fetch_world` берёт `/chart/0/tracks` Deezer (кэш через `catalog.deezer`) → до 30 карточек `catalog.track_item`.
- [x] `fetch_russia`: `apple_russia_lines` парсит Apple Music RSS чарта России (`rss.applemarketingtools.com/api/v2/ru/music/most-played/100/songs.json`) → строки `артист - название` → по одному `/search` Deezer на строку (concurrency 6, кэш 6 ч) + `importer._score`, только уверенные совпадения, несовпавшие пропускаются, порядок сохраняется, первые 30; парсинг/резолв тестируются с подменёнными HTTP/поиском.
- [x] `refresh_charts(db)`: ошибка одного источника не затирает прошлый снимок другого/свой прошлый; успешный пишет `{date_msk, built_at, tracks}`.
- [x] `msk_now`/`msk_date`/`next_midnight_msk` — чистые (UTC+3, без DST), тесты на границе 23:59:59/00:00:00 МСК; `ensure_charts_fresh(db, now)`: нет снимка за сегодняшнюю МСК-дату → обновляет, есть → нет.
- [x] Фоновый цикл запускается в lifespan и отменяется на shutdown (тест на чистую логику, без `sleep`).
- [x] `test_charts.py` зелёный.

**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_charts.py -q` → passed.
**Depends on:** —
**Risk / rollback:** Яндекс может не найти часть треков/поменять API — несовпавшие пропускаются, ошибка не валит полку; снимок без миграций (`meta` уже есть); откат — удалить задачу/файл, полка РФ просто пропадёт.

### T5 — `/api/home` отдаёт полку «Новинки от любимых артистов»

**Goal:** новый `GET /api/home` возвращает полку релизов не старше 7 дней у артистов с лайкнутым треком, с дневной ротацией по 3 трека и кэшем 6 ч; всё играется (карточки `Child`, треки persist).
**Touch:**
- create: `core/app/home.py`
- modify: `core/app/routes/api.py` (`/api/home`), при необходимости `core/app/wave.py` (реюз `to_song`/`persist_tracks` без изменения поведения)
- test: `core/tests/test_home.py` (новый)

**Done when:**
- [x] `GET /api/home?force=0|1` под auth возвращает `{"shelves":[{"key":"new_releases","kind":"new_releases","genre":null,"title":..., "songs":[Child…]}]}`; до `persist_tracks` карточек нет — сначала `wave.persist_tracks`, потом `wave.to_song`.
- [x] Артисты = distinct `tracks.artist_id` из `likes` пользователя (любая дата лайка), не только свежие; альбомы — `catalog.deezer /artist/{id}/albums?limit=10` с кэшем 12 ч.
- [x] Окно релиза `0 <= (сегодня_МСК - release_date).days < 7` (1-го вышел — виден 1–7, 8-го уже нет); ротация: из треклиста релиза `start = (days_since_release*3) % n`, до 3 треков по кругу (день 1/2/3 дают разные срезы; при n≤3 — все).
- [x] Релизы отсортированы по `release_date` убыв. (новый артист 5-го вышел — его 3 трека впереди релиза 1-го), тай-брейк детерминированный; исключены лайкнутое, дизлайки, заглушенные, дубли `track_key`; набрано до 50 треков (меньше — полка короче); пустая полка не возвращается.
- [x] Кэш `catalog_cache` ключ `home:{user_id}` TTL 6 ч; `force=1` пересобирает; при пустом результате и ошибках каталога — `SubsonicError(0, ...)`.
- [x] `test_home.py` зелёный (окно, ротация, сортировка, фильтры, кэш, `force`, persist).

**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_home.py -q` → passed.
**Depends on:** —
**Risk / rollback:** первый сбор долгий из-за альбомов всех артистов (кэш 12 ч на артиста смягчает); откат — убрать роут/файл, данные не меняются кроме `persist_tracks`.

### T6 — `/api/home`: жанровые полки и полки чартов

**Goal:** ответ `/api/home` содержит 4 жанровые полки по топ-жанрам (с добором дефолтами) и полки `chart:world`/`chart:russia` из дневных снимков.
**Touch:**
- modify: `core/app/home.py`, `core/tests/test_home.py`
- test: `core/tests/test_home.py` (расширение)

**Done when:**
- [x] Жанровый профиль берётся как у волны (`wave._actions` → `recommend.profile` → `wave._resolve_genres` → `recommend.profile` с зонтиками → `mix.core_umbrellas`); берутся топ-4 зонтика; недостающие до 4 добиваются дефолтами `Pop`, `Hip-Hop & R&B`, `Rock & Alternative`, `Electronic` без повторов.
- [x] Каждая `genre:<umbrella>` полка (kind `genre`, genre = зонтик): до 12 треков, свежие релизы представителей зонтика впереди + чарты Deezer (`UMBRELLA_DEEZER_GENRES`, `/chart/{genre_id}/tracks`), ≤2 трека с артиста, без дублей `track_key`, без лайкнутого/дизлайка/заглушенных; `Chanson` (нет Deezer-жанра) собирается через представителей/похожих; пустые полки не отдаются.
- [x] `chart:world`/`chart:russia`: до 30 треков из `charts.read_chart`, без пересборки на запросе, фильтр дизлайков/заглушенных/дублей, `persist_tracks`; нет снимка → полки нет; `force=1` чарты не пересобирает.
- [x] Полный ответ `/api/home` имеет согласованный порядок полок: новинки → жанровые (в порядке веса/дефолтов) → мир → РФ; детерминирован в пределах дня.
- [x] Тесты: дефолтные жанры при пустом профиле, ≤2 с артиста, Chanson fallback, чарты из снимка, пустой снимок → нет полки.

**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_home.py -q` → passed.
**Depends on:** T4, T5
**Risk / rollback:** холодный резолв жанров на первом заходе; ошибки Deezer по отдельным зонтикам не роняют остальные; откат — вернуть только `new_releases` полку.

### T7 — Личная библиотека: `getAlbumList2` и `getArtists` от лайков пользователя

**Goal:** «Альбомы» и «Артисты» в Библиотеке показывают только то, что относится к лайкнутым трекам текущего пользователя; ремастеры/издания схлопываются в одну карточку.
**Touch:**
- modify: `core/app/routes/lists.py` (`getAlbumList2`), `core/app/routes/browsing.py` (`getArtists`), `core/app/catalog.py` или новый helper для ключа дедупа
- test: `core/tests/test_library_personal.py` (новый)

**Done when:**
- [x] `getAlbumList2` требует `current_user` и строит выборку из `likes` пользователя (`JOIN tracks/albums/artists`); второй пользователь с другими лайками получает другой список (тест на изоляцию).
- [x] Дедуп изданий по `(normalize(artist), sorted(catalog._album_core_tokens(album)))`: представитель — больше лайкнутых треков, затем больше треков в локальной БД, затем свежее `created_at`, затем `id`; T.A.T.U.-кейс (4 версии) → 1 карточка; одинаковые названия у разных артистов не схлопываются.
- [x] Сортировки `newest`/`recent` (дата последнего лайка в группе убыв.), `alphabeticalByName`/`alphabeticalByArtist`, `random`; пагинация `size/offset` после дедупа; `songCount`/`duration`/`coverArt` в Subsonic-форме.
- [x] `getArtists` требует `current_user`, отдаёт только артистов с ≥1 лайкнутым треком; `albumCount` — число дедуплицированных альбомов этого артиста среди лайкнутых треков.
- [x] Тесты: user-scoping, дедуп, сортировки, пагинация, пустые лайки → пустые списки.

**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_library_personal.py -q` → passed.
**Depends on:** —
**Risk / rollback:** меняется семантика стандартных Subsonic-методов (старые клиенты увидят личное вместо каталога — согласовано); откат — вернуть старые SQL.

### T8 — `/api/artist/{id}`: вся дискография, топ и похожие из Deezer

**Goal:** экран артиста получает полную дискографию Deezer, Deezer-топ и похожих; по любому альбому дискографии можно перейти и увидеть полный треклист.
**Touch:**
- modify: `core/app/routes/api.py` (`/api/artist/{id}`), `core/app/catalog.py` (`artist_with_albums`/новая функция), `core/app/routes/browsing.py` (`getAlbum` — дозавод строки из Deezer по `al_<id>`, если её нет)
- test: `core/tests/test_artist_api.py` (новый)

**Done when:**
- [x] `GET /api/artist/{id}` возвращает `{artist, albums, top, similar}`: `albums` — вся дискография `/artist/{id}/albums?limit=100` (кэш 1 ч, сортировка по дате релиза убыв.), при обходе `ensure_artist`/`ensure_album`; `top` — `/artist/{id}/top?limit=20` через `wave.persist_tracks` (или `ensure_track`) → `Child`; `similar` — `/artist/{id}/related?limit=8`.
- [x] При отказе Deezer: `albums` — локальные строки (как прежний `getArtist`), `top`/`similar` — пустые; экран не падает.
- [x] `getAlbum` по `al_<deezer id>` открывает альбом, заведённый/не заведённый локально (дозаводит строку/треклист из Deezer), а не отдаёт 70.
- [x] Тест: дискография >1 альбома (AC/DC-кейс), ensure_album создаёт строки, top/similar формы, фолбэк при ошибке Deezer, `getAlbum` для нового альбома.
- [x] Существующие тесты `/api/artist`/`getAlbum` не сломаны.

**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_artist_api.py core/tests/test_browsing.py core/tests/test_subsonic.py -q` → passed.
**Depends on:** —
**Risk / rollback:** `ensure_album` пополняет `albums` каталогом Deezer (не влияет на личную библиотеку — она из лайков); откат — вернуть старую `artist_with_albums`.

### T9 — Клиентская «Главная»: три вида полок из `/api/home`

**Goal:** Главная показывает полки «Новинки», 4 жанровые и чарты мир/РФ трековыми карточками; тап играет полку очередью; старые полки и переходы убраны.
**Touch:**
- modify: `client/shared/src/main/kotlin/com/ozgen/navicloud/core/network/DmuApi.kt`, `.../dto/` (HomeResponse/HomeShelf), `.../data/MusicRepository.kt` (home), `client/sharedUi/.../screens/home/HomeScreen.kt`, `client/sharedUi/.../components/ForYouCards.kt`, `client/shared/src/main/i18n/{ru,en,tr,de}.json`, `keys.json`
- test: `client/shared/src/test/...` (парсинг `/api/home`, маппинг заголовков/локализация, чистый выбор контекста запуска полки)
- удалить/вычистить: старые домашние полки (`homeSections`-использование, радио/похожие/rediscover на Главной), маршрут `section/...`, если больше не используется

**Done when:**
- [x] `DmuApi.home(force)` и DTO парсят `{shelves:[{key,kind,genre,title,songs}]}`; неизвестные поля игнорируются (kotlinx.serialization defaults).
- [x] `HomeScreen`: шапка (приветствие, настройки, поиск) остаётся; полки рендерятся в порядке сервера горизонтальными рядами трековых карточек; пустые полки скрываются; скелетоны на загрузке; ошибка всей главной → «Повторить»; pull-to-refresh → `force=true`.
- [x] Заголовки локализуются по ключам (`new_releases`, `chart:world`, `chart:russia`, 9 `genre:<umbrella>`), fallback — `title` сервера; ключи есть во всех 4 локалях и `keys.json`.
- [x] Тап по треку полки запускает очередь = весь список полки с этого трека (`PlaybackContext.AllSongs`, label = заголовок полки).
- [x] Старые полки (`getAlbumList2`-главная, радио, похожие, rediscover) с Главной удалены; мёртвые i18n-ключи вычищены.
- [x] `:shared:test` и компиляция Android/desktop зелёные; ручной smoke на desktop/телефоне: 3 вида полок, refresh, тап играет полку.

**Verify:** `client\gradlew.bat :shared:test :app:compileDebugKotlin :desktop:compileKotlin --console=plain` → BUILD SUCCESSFUL; smoke: открыть Главную против живого сервера — видны новинки/4 жанра/мир/РФ, пустые скрыты.
**Depends on:** T5, T6
**Risk / rollback:** на старом сервере `/api/home` 404 → Главная покажет ошибку; выкатывать после сервера; откат — вернуть старый HomeScreen.

### T10 — Клиентская «Библиотека»: убрать вкладку «Треки»

**Goal:** в Библиотеке не осталось дублирующей вкладки «Треки»; «Любимое» — единственный список треков; «Альбомы»/«Артисты» работают от личных серверных списков.
**Touch:**
- modify: `client/sharedUi/.../screens/library/LibraryScreen.kt` (enum `LibraryTab`, UI, загрузка/пагинация `SONGS`), `client/shared/src/main/i18n/{ru,en,tr,de}.json`, `keys.json`
- test: компиляция + smoke; при необходимости чистый тест на соответствие вкладок

**Done when:**
- [x] `LibraryTab.SONGS` удалён из enum/UI; нет кода `allSongs`-пагинации/строки поиска-фильтра для удалённой вкладки (сам `MusicRepository.allSongs` можно удалить, если не используется).
- [x] Вкладки: «Плейлисты», «Альбомы», «Артисты», «Любимое»; сортировка альбомов «По названию/По дате» работает на обновлённом `getAlbumList2` (личные альбомы с дедупом); `getArtists` показывает личных артистов.
- [x] Мёртвые i18n-ключи `libraryTabSongs`/`libraryCtxAllSongs` (если не используются) убраны из 4 локалей + `keys.json`.
- [x] Сборка и тесты зелёные; ручной smoke: в «Альбомах» у T.A.T.U. одна карточка на версию-группу вместо 4 дублей, «Артисты» — только из любимых.

**Verify:** `client\gradlew.bat :shared:test :app:compileDebugKotlin :desktop:compileKotlin --console=plain` → BUILD SUCCESSFUL; smoke по вкладкам Библиотеки на новом сервере.
**Depends on:** T7
**Risk / rollback:** старый сервер без личных списков покажет пустую библиотеку — выкатывать после сервера; откат — вернуть вкладку из git.

### T11 — Клиент: экран артиста на `/api/artist/{id}` и радио артиста

**Goal:** экран артиста показывает всю дискографию, Deezer-топ и похожих; «Играть»/«Перемешать» запускают радио артиста (волна от артиста), а не обход альбомов.
**Touch:**
- modify: `client/shared/src/main/kotlin/com/ozgen/navicloud/core/network/DmuApi.kt`, `.../dto/`, `.../data/MusicRepository.kt` (artistDetail, удаление topSongs/artistRadio-вызовов), `client/sharedUi/.../screens/artist/ArtistScreen.kt`, `client/shared/src/main/kotlin/com/ozgen/navicloud/playback/PlayerApi.kt` (идемпотентный setShuffle/способ включить shuffle), контроллеры Android/desktop (реализация setShuffle)
- test: `client/shared/src/test/...` (DTO/маппинг, чистая логика запуска: seedArtistId = id, shuffle включён для «Перемешать»)

**Done when:**
- [x] `repo.artistDetail(id)` ходит в `GET /api/artist/{id}`; `ArtistScreen` показывает `albums` (вся дискография), `top` («Популярное»), `similar`; пустые секции скрыты; ошибка сети → сообщение/повтор, без падения.
- [x] «Играть»: `repo.waveChunk(count=50, seedArtistId=<deezer id>)`, при успехе `player.play(songs, context = PlaybackContext.Wave(seedArtistId = id), contextLabel = artist.name)`; кнопка disabled на время загрузки; пустой ответ → тост, как сейчас при ошибке.
- [x] «Перемешать»: то же самое, но перед стартом shuffleMode включён (idempotent `setShuffle(true)`), повторные нажатия не выключают shuffle.
- [x] `getTopSongs`/`getArtistInfo2`/`repo.topSongs` из клиентского пути экрана артиста не вызываются; лайк альбома/артиста в API не добавлен, авто-скачивание/автолайк треков дискографии отсутствует (проверить, что `LikeDownloads` не вызывается на этих экранах).
- [x] `:shared:test :desktop:test` и компиляция обеих платформ зелёные; ручной smoke: AC/DC — много альбомов, топ, похожие; «Играть» запускает радио AC/DC, «Перемешать» — его же с shuffle.

**Verify:** `client\gradlew.bat :shared:test :desktop:test :app:compileDebugKotlin :desktop:compileKotlin --console=plain` → BUILD SUCCESSFUL; smoke AC/DC на новом сервере.
**Depends on:** T8
**Risk / rollback:** полная дискография — много карточек, но без запроса всех треклистов; откат — вернуть локальный `repo.artist`.

### T12 — Финальный прогон, ручной smoke и документация

**Goal:** весь набор тестов сервера и клиента зелёный; ручной smoke по трём пунктам пройден; статус-файлы и решение записаны.
**Touch:**
- modify: `02_Projects/Dmu/decisions.md` (новое решение 25 про личную библиотеку/Главную/удаление микса), `TASKS.md`/`STATUS.md` (если нужно), `docs/plans/2026-12-19-home-library-wave-tasks.md` (отметки `[x]`)
- при необходимости: правки по итогам smoke

**Done when:**
- [x] Сервер: `pwsh -File scripts/test.ps1` → все pytest + node + проверка синтаксиса зелёные, напечатано число тестов (> 0).
- [x] Клиент: `client\gradlew.bat :shared:test :desktop:test :app:compileDebugKotlin :desktop:compileKotlin --console=plain` → BUILD SUCCESSFUL, все тесты зелёные.
- [x] Smoke на desktop и Android (после деплоя сервера и сборки): «Любимое» → дальше только лайки (шаффл вкл/выкл/конец), Волна → автозапуск и отсутствие микса, Главная → 3 вида полок/refresh, Библиотека → нет «Треков», альбомы без дублей, артист с полной дискографией и радио.
- [x] Решение 25 в `decisions.md` и отметки в списке задач; закоммичено (сервер — основной репозиторий, клиент — `client`).

**Verify:** `pwsh -File scripts/test.ps1` → `all tests passed`; `client\gradlew.bat :shared:test :desktop:test :app:compileDebugKotlin :desktop:compileKotlin --console=plain` → BUILD SUCCESSFUL; ручной чеклист выше.
**Depends on:** T1–T11
**Risk / rollback:** ничего не деплоим без зелёного полного прогона; откат — по задачам выше (миграций нет).
