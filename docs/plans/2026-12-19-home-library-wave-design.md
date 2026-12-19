# Библиотека, Главная и Волна — design

**Goal:** «Библиотека» становится личной (лайкнутые треки → альбомы/артисты), «Главная» — тремя живыми полками (новинки от любимых, 4 жанровые полки, дневные чарты мира и РФ), «Волна» — только волной, которая стартует сама при входе на вкладку, а «Микс дня» удаляется отовсюду.

**Non-goals:** веб-клиент (остаётся как есть); ML/эмбеддинги; ручные настройки жанров; лайк альбома/артиста и авто-скачивание дискографии; изменение `AllSongs`/`Playlist`-дозаправки; новые внешние сервисы; чарт СНГ (у Яндекса не нашли — не выдумываем).

**Approach:** избранное получает собственный `PlaybackContext.Favorites`, который при endless-дозаправке продолжает только избранным (и зацикливает его). «Микс дня» вычислялся на клиенте из случайностей — удаляется целиком вместе с блоком на экране «Волна»; «Волна» при входе на вкладку сама запускает личный поток (пустой `PlaybackContext.Wave()`). Сервер получает `home.py` с тремя полками через `GET /api/home`; чарты — общие дневные снимки, РФ-чарт берётся из публичного Apple Music RSS (чарт России) и резолвится в Deezer по расписанию в 00:00 МСК (публичный API Яндекса отдаёт с VPS 451, поэтому источник заменён). `getAlbumList2`/`getArtists` становятся user-scoped по `likes` и дедуплицируют издания; экран артиста тянет из Deezer всю дискографию, топ и похожих через `/api/artist/{id}`, «Играть/Перемешать» запускают радио артиста; вкладка «Треки» удаляется.

**Current state:**
- «Любимое» — `likes` пользователя (`getStarred2`), но тап по треку идёт без контекста, а в сгруппированном виде в очередь попадает только группа-альбом ([LibraryScreen.kt](../../client/sharedUi/src/commonMain/kotlin/com/ozgen/navicloud/ui/screens/library/LibraryScreen.kt)); продолжение для `null`/`AllSongs`/`Playlist` — `randomSongs` ([QueueCore.kt](../../client/shared/src/main/kotlin/com/ozgen/navicloud/playback/QueueCore.kt)). Волна сама включает endless (`endlessAfterPlay`), поэтому после избранного играет случайный каталог.
- «Треки» (`search3("")`) — вся таблица `tracks` (результаты поиска, волны, импорт, все пользователи); «Альбомы» (`getAlbumList2`) и «Артисты» (`getArtists`) — весь каталог без `user_id` и без дедупа изданий; `getTopSongs`/`getArtistInfo2` — заглушки (`fallback.py`), `getArtist` отдаёт только локальные альбомы. Отсюда «AC/DC — 1 альбом» и 4 карточки T.A.T.U.
- Микс дня считается на клиенте (`MusicRepository.naviCloudMix` → `ForYouMixer`), кэшируется локально — ПК и телефон собирают разное; `materializeNaviCloudMix` упирается в заглушки плейлистов сервера (`fallback.py`).
- Экран «Волна» показывает карточку микса + hero волны, стартует только по нажатию и передаёт старый `PlaybackContext.Wave(artistId)`.
- Главная: 5 полок `getAlbumList2` (recent/newest/frequent/random/starred) + «Радио артиста»/«Похожие»/«Rediscover»; те же альбомы повторяются во всех полках.

Согласованные решения (2026-12-19): библиотека = лайки, «Треки» убрать, альбомы с лайкнутыми треками схлопывать по изданиям; экран артиста — вся дискография Deezer + топ + похожие, лайк альбома/артиста ничего не скачивает и не лайкает; Главная = 3 вида полок (новинки, 4 жанровые, чарты мир/РФ); микс дня удалить; волна автозапускается на вкладке кроме уже играющей/поставленной на паузу; «Новинки» — релизы любимых артистов не старше 7 дней с ротацией по 3 трека в день; чарты — общий дневной снимок, обновление в 00:00 МСК; старый плейлист «Микс дня» удалить.

---

## 1. Модули и границы

### 1.1 Клиент — плеер и избранное

- `PlaybackContext.Favorites` (data object) в [PlayerApi.kt](../../client/shared/src/main/kotlin/com/ozgen/navicloud/playback/PlayerApi.kt:22). `@Serializable`, как остальные контексты; remote control (`RcMapping`/`RemotePlayerController`) сериализует полиморфно — отдельного поля не требует.
- `LibraryScreen` (вкладка «Любимое»):
  - тап по треку кладёт в очередь **весь** плоский список избранного (с учётом строки поиска, если она непустая), старт с нажатого `i`; группировка по альбомам — только представление;
  - `shuffleAll` на вкладке «Любимое» играет тот же список с контекстом `PlaybackContext.Favorites`, порядок шаффлит штатный shuffleMode плеера (без `favs.shuffled()` в коде);
  - контекст-лейбл — `strings.libraryTabFavorites`.
  - Офлайн-ветка `shuffleAll` тоже ставит `Favorites`.
- `QueueCore.fetchContinuation` ([QueueCore.kt](../../client/shared/src/main/kotlin/com/ozgen/navicloud/playback/QueueCore.kt)):
  - для `Favorites`: `music.starred().songs` (кэш `starred`), убрать `excludeIds`, взять первые `chunk`; если после фильтра пусто — вернуть избранное с начала списка (до `chunk`), чтобы endless зациклил библиотеку, а не ушёл в random;
  - offline-ветка уже отдаёт `downloads.allDownloadedSongs().shuffled()` — не трогаем;
  - `AllSongs`, `Playlist`, `Artist`, `Genre`, `Album`, `null` — без изменений.
- Контроллеры Android ([PlayerController.kt](../../client/app/src/main/java/com/ozgen/navicloud/playback/PlayerController.kt)) и desktop ([MpvPlayerController.kt](../../client/desktop/src/main/kotlin/com/ozgen/navicloud/desktop/MpvPlayerController.kt)):
  - в endless-дозаправке передают `existingIds` в `fetchContinuation` (параметр `excludeIds` уже есть в порту [PlayerPorts.kt](../../client/shared/src/main/kotlin/com/ozgen/navicloud/playback/PlayerPorts.kt:20));
  - для `Favorites` добавляют кандидатов **без** повторного `.filter { it.id !in existingIds }` (повторный круг даёт те же id; uid у элементов очереди свой, дубли id легальны);
  - перед вставкой проверяют, что `playbackContext is PlaybackContext.Favorites` (как у волны — защита от позднего ответа после смены контекста);
  - `continuationFor` возвращает контекст без изменений.
- `WaveScreen` / `WaveViewModel`:
  - удалить микс: `WaveUiState.mix/mixLoading/mixPlaylistId`, `loadMix`, `playMix`, импорт `MixHeroCard/MixHeroStrip/MixResult`, блок в UI, `homeMixTitle`;
  - `play(index, label)` передаёт `PlaybackContext.Wave()` (без `songs[start].artistId`);
  - автозапуск: после первой успешной загрузки непустой волны, если `player.currentContext !is PlaybackContext.Wave` (или `currentTrack == null`), один раз вызвать `play(0, homeWaveSection)`; если текущий контекст `Wave` (играет или пауза) — no-op. Флаг `autoStartDone` в состоянии VM/экрана, чтобы recomposition не перезапускал.
- `MusicRepository`: удалить `naviCloudMix`, `materializeNaviCloudMix`, `naviCloudMixPlaylistId`, `saveMixState`, `forYouSeeds`, `similarArtistShelf`, `radioArtists`, `rediscoverAlbums`, `artistRadio`, `NAVICLOUD_MIX_NAME`, `MixState`, `DailyMix`, `mixBuiltThisRun`; `wave()` сохраняет дневной кэш `foryou:wave` (это не микс, а первая пачка волны).
- `ForYouCards.kt`: удалить `MixHeroStrip`, `MixHeroCard`; `RadioCard`, `WaveHero*` остаются для новых полок/волны? — `RadioCard` больше не используется на Главной, удалить; `WaveHero*` остаются. i18n: убрать `homeMixTitle`, `homeRadioSection`, `homeSimilarSection`, `homeRediscoverSection`, `homeSectionTitle`, `homeSeeAll` (если больше не используются), `homeGenre*`/`homeChart*`/`homeNewReleases*` — добавить в `ru/en/tr/de` + `keys.json` (сборка `:shared` сверяет keys).

### 1.2 Клиент — Главная

- `DmuApi`: `@GET("home") suspend fun home(@Query("force") force: Boolean = false): HomeResponse`.
- DTO `HomeResponse(shelves: List<HomeShelf>)`, `HomeShelf(key: String, kind: String, genre: String? = null, title: String, songs: List<SongDto>)`; маппинг `song.toModel()` — как у `WaveDto.song`.
- `MusicRepository.home(force)` — тонкая обёртка, без локального кэша (серверный кэш 6 ч; офлайн — ошибка → прежние данные в state).
- `HomeScreen`/`HomeViewModel`: шапка (приветствие, настройки, поиск) остаётся; ниже — полки из `/api/home`. Каждая полка — горизонтальный `LazyRow` трековых карточек (обложка, название, артист); тап играет всю полку очередью с нажатого трека (`PlaybackContext.AllSongs`, `contextLabel = локализованный заголовок полки`), пустые полки скрываются. Скелетоны на время загрузки; ошибка всей Главной — текст + «Повторить»; pull-to-refresh → `force=true`.
- Локализация заголовков: ключи известны клиенту (`new_releases` → `homeNewReleasesTitle`, `chart:world` → `homeChartWorld`, `chart:russia` → `homeChartRussia`, `genre:<umbrella>` → `homeGenrePop`, `homeGenreElectronic`, `homeGenreHipHopRnb`, `homeGenreRockAlt`, `homeGenreAfroLatin`, `homeGenreJazzClassical`, `homeGenreChanson`, `homeGenreFolkAcoustic`, `homeGenreBlues`); неизвестный ключ → `title` с сервера.
- Удалить старые домашние функции/полки (`homeSections`, `homeRadioSection`, `similar/shelf`, `rediscover`, `SectionScreen`-переходы с Главной; `SectionScreen` оставить маршрутом, если где-то ещё достижим, иначе удалить вместе с `getAlbumList2` из Home-кода).

### 1.3 Сервер — `home.py` и `/api/home`

- Новый `core/app/home.py` — оркестратор Главной; сеть/ДБ в конце файла, чистые части отдельно (тестируются без HTTP).
- `GET /api/home?force=0|1` в `routes/api.py` (auth как у остальных `/api`): возвращает `{"shelves": [...]}`; каждая полка `{key, kind, genre, title, songs}`; `songs` — `wave.to_song(track)` (Subsonic `Child`); перед ответом `wave.persist_tracks` для всех собранных треков (одна транзакция), чтобы всё сразу игралось и скробилось.
- Кэш ответа: `catalog_cache`, ключ `home:{user_id}` (JSON `{built_at, shelves}`) TTL **6 часов**; `force=1` пересобирает и перезаписывает. Полки строятся последовательно/параллельно через `asyncio.gather`, ошибки отдельных источников не роняют ответ; если не собралась ни одна полка и были ошибки каталога — `SubsonicError(0, ...)` как у волны (клиент не путает «пусто» с «упало»).
- **`new_releases`** (`kind="new_releases"`):
  - артисты = distinct `tracks.artist_id` из `likes` пользователя (любой лайк, когда угодно; заглушенные/дизлайкнутые не исключаются из списка артистов, но их релизы фильтруются по трекам);
  - для каждого артиста из лайков (**все** артисты, не только свежие лайки; `catalog.deezer /artist/{id}/albums?limit=10`, кэш 12 ч, чтобы не бить по VPS) — релизы с `release_date` в окне **7 дней**: `0 <= (today_msk - release_date).days < 7` (вышел 1-го — виден 1–7, 8-го уже нет);
  - из релиза берём `min(3, len(tracks))` треков с дневной ротацией: `start = (days_since_release * 3) % n`, далее по кругу (треклист из `/album/{id}/tracks`, кэш 1 ч); день 1 — треки 0–2, день 2 — 3–5, и т.д.;
  - исключаем уже лайкнутое, дизлайки, заглушенных артистов, дубли по `track_key`;
  - релизы сортируются по `release_date` убыв. (новое вперёд), при равенстве — по артисту/id; треки набираются по 3 с релиза (с дневной ротацией) до потолка полки **50 треков**; техограничений на длину нет — набралось меньше, значит полка короче; пустая полка не возвращается.
- **Жанровые полки** (`kind="genre"`, `genre=<umbrella>`, ключ `genre:<umbrella>`):
  - профиль жанров как у волны: `wave._actions` → `recommend.profile` → топ артистов → `wave._resolve_genres` → `recommend.profile` с зонтиками → `mix.core_umbrellas`, берём топ-4; если меньше 4 — добиваем дефолтами `Pop`, `Hip-Hop & R&B`, `Rock & Alternative`, `Electronic` (без повторов), чтобы полок всегда было 4 при живом каталоге;
  - содержимое полки (до 12 треков, ≤2 с артиста, без повторов `track_key`): свежие релизы представителей зонтика (`wave._fresh_albums`/`_album_tracks` по артистам зонтика из истории) + жанровые чарты Deezer (`genres.UMBRELLA_DEEZER_GENRES`, `/chart/{genre_id}/tracks`, кэш 1 ч), свежие вперёд; для `Chanson` (нет Deezer-жанра) — топы представителей зонтика и похожих через `wave._related`;
  - фильтры: убрать лайкнутое (кроме ничего), дизлайки, заглушенных, дубли, `wave.read_history` played-14-дневное? — **не** убираем played (полка не обязана быть незнакомой), но лайкнутое убираем; пул собран → `recommend.score_candidates`/`mix` не обязателен: детерминированная раскладка свежие→чарт с лимитом на артиста (2) и чередованием.
- **Чарты** (`kind="chart"`, ключ `chart:world` / `chart:russia`): читаются из дневных снимков `core/app/charts.py` (см. 1.4), до 30 треков каждый, без персонализации (только убрать дизлайки/заглушенных/дубли), `persist_tracks`; пустой/недоступный снимок → полки нет.
- Тай-брейк и все выборки детерминированы (сортировка по `(release_date, artist_id, album_id, track_no/id)`), чтобы один и тот же пользователь в один день видел одинаковое на ПК и телефоне.

### 1.4 Сервер — `charts.py`, чарт РФ (Apple Music RSS), расписание

- Новый `core/app/charts.py`:
  - `fetch_world(db_path)`: `catalog.deezer("/chart/0/tracks", {"limit": 50}, ttl=...)` → карточки треков через `catalog.track_item`.
  - `fetch_russia(db_path)`: Apple Music RSS чарта России `https://rss.applemarketingtools.com/api/v2/ru/music/most-played/100/songs.json` (публичный, без ключа; доступен с VPS, в отличие от Яндекс-API, который отдаёт 451) → строки `"Артист - Название"` → по одному `/search` Deezer на строку (concurrency 6, кэш 6 ч) + `importer._score`: только уверенные совпадения, порядок чарта сохраняется, первые 30 → карточки `catalog.track_item`; `ensure_track` не нужен — `persist_tracks` при отдаче.
  - `refresh_charts(db_path)`: собирает оба снимка, пишет JSON в `meta` (таблица уже есть, без миграции): `meta.key = 'chart_world'|'chart_russia'`, `value = {"date_msk": "YYYY-MM-DD", "built_at": ISO, "tracks": [...]}`; ошибка одного источника не затирает его прошлый снимок.
  - `read_chart(db_path, which) -> list[dict]`: читает снимок без TTL-проверки; если нет/битый JSON → `[]`.
  - `msk_now()`/`msk_date()`/`next_midnight_msk(now)` — чистые функции (МСК = UTC+3, без DST), тестируются с подменённым временем.
  - `charts_loop(db_path, stop_event)`: при старте — если снимка за сегодняшнюю МСК-дату нет, `refresh_charts` сразу; дальше sleep до ближайших 00:00 МСК → `refresh_charts` → повтор; при ошибке — лог и повтор через час. Запускается `asyncio.create_task` в lifespan `main.py` (рядом с `prune_plays`/`prune_listens`), отменяется на shutdown.
- `/api/home` только читает снимки (`read_chart`), никакого резолва на запросе; обновление Главной (`force=1`) чарты не пересобирает.

### 1.5 Сервер — личная библиотека и экран артиста

- `getAlbumList2` ([routes/lists.py](../../core/app/routes/lists.py:52)): `user: Principal = Depends(current_user)`. Выборка: `likes l JOIN tracks t ON t.id=l.track_id JOIN albums al ... JOIN artists ar ... WHERE l.user_id = ?`. В Python дедуп по ключу `(normalize(ar.name), tuple(sorted(catalog._album_core_tokens(al.name))))`: представитель — больше лайкнутых треков в альбоме, затем больше треков в локальной БД, затем свежее `al.created_at`, затем `al.id`; `songCount`/`duration` — по локальным трекам представителя; `coverArt = al.id`. Сортировки: `newest`/`recent` — по дате последнего лайка в группе (убыв.), `alphabeticalByName`/`alphabeticalByArtist` — по нормализованному имени; `random` — стабильно в рамках дня (seed из user+date), иначе не важен; пагинация `size/offset` — после дедупа. Функция дедупа чистая и тестируется отдельно.
- `getArtists` ([routes/browsing.py](../../core/app/routes/browsing.py:83)): `user: Principal = Depends(current_user)`, только артисты с ≥1 лайкнутым треком пользователя; `albumCount` — число дедуплицированных альбомов этого артиста среди лайкнутых треков (тот же ключ), `coverArt` — обложка свежего альбома/`artists.cover_art`; группировка по буквам как сейчас.
- `GET /api/artist/{id}` ([routes/api.py:217](../../core/app/routes/api.py:217)) расширяется до `{artist, albums, top, similar}`:
  - `albums` — вся дискография Deezer `catalog.deezer /artist/{id}/albums?limit=100` (кэш 1 ч), при обходе `ensure_artist`/`ensure_album` для каждого (чтобы `getAlbum` по клику находил строку и лениво догружал треклист — существующий `_persist_album_detail`), отсортированы по дате релиза убыв.; если Deezer упал — локальные альбомы из `albums` (как раньше);
  - `top` — Deezer `/artist/{id}/top?limit=20` → `catalog.track_item` (без `ensure_track`: `getAlbum`/`/rest/stream` через `/api/play` заводит трек; для кликабельности клиент шлёт `ids` в `/api/play` как сейчас; либо `ensure_track` при отдаче — решение: `wave.persist_tracks` для `top`, чтобы id гарантированно были в каталоге);
  - `similar` — Deezer `/artist/{id}/related?limit=8` → `{id: "ar_<id>", name, coverArt}` (обложка — картинка артиста Deezer через `artist_picture`? `catalog.artist_item` уже отдаёт picture — вернуть `picture`/cover в форме клиента);
  - кэш 1 ч через `catalog.deezer` TTL; при полном отказе Deezer — 503/ошибка каталога, клиент показывает локальный фолбэк (`repo.artist` через старый `getArtist` оставляем в сервере как фолбэк).
- Клиент `ArtistScreen`/`MusicRepository`:
  - новый DTO/метод `DmuApi.artist(id)` + `repo.artistDetail(id)`; экран грузит его вместо `getArtist`+`getArtistInfo2`+`getTopSongs`;
  - показывает все альбомы дискографии (грид/лента как сейчас), «Популярное» из `top`, похожих артистов из `similar`; для пустых секций секции скрываются;
  - «Играть» = радио артиста: `repo.waveChunk(count = 50, seedArtistId = <deezer id>)` → `player.play(songs, context = PlaybackContext.Wave(seedArtistId = id), contextLabel = name)`; «Перемешать» — то же, плюс включает `player.setShuffle(true)` (добавить идемпотентный метод или `toggleShuffle()` при выключенном — в `PlayerApi`; в desktop/Android — установка `shuffleModeEnabled = true`), затем тот же старт;
  - `topSongs`/`getTopSongs`/`getArtistInfo2` из клиента убираются; серверные заглушки остаются для чужих клиентов.
- Лайк альбома/артиста: не добавляем. `annotation.star` по-прежнему принимает только `id` трека (альбом/артист — пустой `ok()`); `LikeDownloads` реагирует только на треки — никаких авто-лайков и авто-скачиваний.

### 1.6 Сервер — удаление «Микса дня»

- В `main.py` при старте (или одноразово в скрипте миграции без версии) — идемпотентный `DELETE FROM playlists WHERE name = 'NaviCloud Mix'` (+ `playlist_items` каскадом). В текущем сервере плейлисты — заглушки, так что строк, скорее всего, нет; запрос дешёвый и ничего другого не трогает. Тест: строка с этим именем удаляется, чужая остаётся.

---

## 2. Поток данных и владение состоянием

- **Главная**: `HomeScreen` → `repo.home(force)` → `/api/home` → `home.shelves_for_user(db, user_id, force)`:
  1. если `not force` и `catalog_cache['home:{uid}']` свежее 6 ч → вернуть сохранённый payload;
  2. иначе собрать 3 вида полок (сеть Deezer/Яндекс + чтение снимков чартов);
  3. `wave.persist_tracks` по всем трекам, собрать `Child`-карточки (`wave.to_song`), положить payload в `catalog_cache`, вернуть.
  Источник правды для чартов — `meta.chart_*` (обновляется только планировщиком в 00:00 МСК); источник правды для «Новинок» и жанров — живые Deezer-ответы (кэш 1 ч в `catalog_cache`) + `likes`/профиль пользователя. Никаких новых таблиц — `SCHEMA_VERSION = 11` не меняется.
- **Библиотека**: `likes` пользователя → SQL → дедуп изданий в Python → ответы `getAlbumList2`/`getArtists` (read-only, без записи). Экран артиста: `/api/artist/{id}` → Deezer (кэш) → `ensure_artist`/`ensure_album` + `persist_tracks(top)` → ответ; открытие альбома — существующий `getAlbum` (ленивый `_persist_album_detail`). `getAlbum` для альбома, которого нет локально, но есть в Deezer-дискографии, найдёт строку, если `/api/artist` её завёл; на всякий случай `getAlbum` может дозаводить строку из Deezer по `al_<id>`, если её нет (без падения 70).
- **Очередь/плеер**: `Favorites` — только контекст в памяти/последнем состоянии очереди; источник продолжения — `getStarred2`. `PlaybackContext` сохраняется в remote snapshot как раньше (`@Serializable`). Волна: автозапуск — флаг в VM экрана; приложение ничего не персистит про «уже запускали».
- **Удалённый микс**: состояние не хранится; старый локальный кэш `foryou:mix`/`foryou:mixstate` на устройствах просто перестаёт читаться (можно удалять при удобной инвалидации, не обязательно); серверные строки `NaviCloud Mix` чистятся на старте.

---

## 3. Отказы и совместимость

- **Deezer недоступен**: Главная отдаёт то, что собралось (жанры/новинки могут отсутствовать, чарт мира — из последнего снимка); если полок нет и были ошибки — ошибка 0 (Subsonic-конверт), клиент показывает «Повторить». Экран артиста: `/api/artist` → ошибка каталога; клиент оставляет локальный фолбэк (если есть) и показывает сообщение/повтор. Библиотека работает целиком на локальной БД (лайки/треки/альбомы), Deezer нужен только для полного треклиста/дискографии.
- **Apple RSS / поиск Deezer для чарта РФ недоступны**: `refresh_charts` логирует ошибку, старый снимок РФ остаётся; если снимка нет — полки `chart:russia` нет, остальные полки и мир живут. Несовпавшие строки пропускаются молча (полка короче 30, не пустая).
- **Планировщик чартов**: при рестарте в течение дня снимок за сегодня уже есть → не пересобираем; если сервер лежал в полночь — на старте увидит `date_msk != today` и обновит сразу. При ошибке — повтор через час, не блокируя приложение (фоновая задача, ошибки ловятся).
- **Повторы/лайки**: «Новинки»/жанровые полки могут показать трек, который пользователь уже видел вчера (ротация/обновление пула) — это нормально; лайкнутое из полок исключается; лайк из полки сразу скрывает трек при следующем обновлении (TTL/force).
- **Старые клиенты**: `getAlbumList2`/`getArtists` теперь user-scoped (личная библиотека вместо каталога) — старый Андроид/десктоп станет показывать личное; это желаемое поведение. `/api/home` — новый эндпоинт, старые клиенты его не зовут; их Главная продолжает работать на `getAlbumList2` (но теперь там альбомы из лайков — ок) и старом миксе (считается локально, сервер не мешает). Веб не трогаем.
- **Персистентность/очередь**: старый `AllSongs`/`Playlist` не ломаются; новый `Favorites` при откате клиента неизвестен старой сборке — очередь с ним восстанавливается как просто список (контекст не персистится в `PersistedQueueState` — там только треки/лейбл), безопасно.
- **Автозапуск волны**: при ошибке/пустой волне — не стартует, экран показывает ошибку/«Повторить»; если играет другой контекст — он перебивается только после успешной загрузки волны (не при ошибке сети); при уже играющей/на паузе волне — no-op (сравнение `currentContext is Wave` + наличие `currentTrack`).
- **Данные**: миграций нет; удаляются только строки `NaviCloud Mix` в `playlists`; лайки/треки/альбомы не удаляются (дедуп — только на чтение).

---

## 4. Тесты (швы и что доказывают)

Сеть в тестах не трогается: Deezer/Яндекс подменяются на границах (`catalog.deezer`, HTTP-клиент Яндекса, `wave._gather`-подобные фейки), время — подменой `now`.

**Уровень 2 (тихие поломки — очередь/кэш/расписание):**
- `QueueCore.fetchContinuation` для `Favorites` (`shared/src/test`): порядок избранного, `excludeIds` убирает уже стоящие, после исчерпания — второй круг с начала, пустые лайки → пусто, offline не ходит в сеть; `PlaybackRules` — `endlessAfterPlay`/`continuationFor` не меняются для других контекстов.
- Контроллерная логика добавления `Favorites` без повторного фильтра id (чистая функция/фейк-плеер в `:shared:test` или `:desktop:test`, как `PlaybackContinuityTest`): второй круг не теряется, поздний ответ после смены контекста не добавляется.
- `charts.next_midnight_msk`/`msk_date` (подмена времени, граница 23:59:59/00:00:00 МСК = 21:00 UTC), `refresh_charts` при ошибке источника не затирает старый снимок, `charts_loop`/однократный `ensure_charts_fresh` при старте: нет снимка за сегодня → обновляет; снимок есть → нет.

**Уровень 1 (чистые функции и HTTP):**
- `home.py`: новинки — только артисты с лайкнутым треком (когда угодно лайкнутым), окно `0 <= age < 7` (1-го вышел — виден 1–7, 8-го нет), ротация 3 треков по дням (день 1/2/3 разные срезы, для альбома ≤3 — все), сортировка релизов по дате убыв., фильтр лайкнутого/дизлайка/заглушенных/дублей, потолок 50 треков; жанровые полки — топ-4 из профиля + добор дефолтами, без Deezer-жанра (Chanson) через представителей, ≤2 с артиста; пустые полки не отдаются.
- `charts.py`: `fetch_russia` парсит Apple RSS чарта России, резолвит строки через `/search` Deezer и `importer._score`, пропускает несовпавшие, сохраняет порядок, пишет `meta`; `fetch_world` → 30 карточек.
- Библиотека: `getAlbumList2`/`getArtists` user-scoped (два пользователя — разные альбомы/артисты), дедуп изданий (T.A.T.U.-кейс: 4 релиза → 1 карточка; разные артисты с одинаковым названием не схлопываются), сортировки/пагинация после дедупа; `getArtists.albumCount` — число дедупнутых альбомов; `/api/artist/{id}` отдаёт полную дискографию/топ/похожих, заводит альбомы для перехода, при падении Deezer — фолбэк; `star` альбома/артиста не создаёт лайков треков.
- `/api/home` round-trip: форма ответа (`shelves[].songs` в Subsonic-`Child`), `persist_tracks` до карточек, `force=1` пересобирает, TTL 6 ч без force, ошибка каталога при пустом результате.
- Удаление `NaviCloud Mix`: строка удаляется, чужая остаётся.
- Клиентские DTO/парсеры (`HomeShelf`, `/api/artist`) и i18n-ключи (сборка `:shared` проверяет `keys.json`).

**Уровень 0 (сборка и ручной smoke):**
- `pwsh -File scripts/test.ps1`; `client\gradlew.bat :shared:test :desktop:test :app:compileDebugKotlin :desktop:compileKotlin --console=plain`.
- Ручной на десктопе и телефоне: Главная — 3 вида полок, новые впереди, ротация на следующий день, пустые/упавшие полки скрыты, refresh; Волна — автозапуск при входе, повторный вход при играющей/паузе не перезапускает, микса нет; Библиотека — «Треки» нет, «Любимое» играет дальше только лайки (шаффл вкл/выкл, loop при endless), альбомы без дублей, артист AC/DC — вся дискография, Играть/Перемешать = радио, лайк альбома/артиста не качает треки.

---

## 5. Риски и откат

- **Резолв чарта РФ в Deezer**: часть треков может не найтись/сматчиться криво. Митигация: строгий `importer._score` (как импорт, порог как в импорте), пропуск сомнительных, снимок в `meta`, лог числа несовпавших; если Apple изменит RSS или поиск Deezer ляжет — полка РФ просто пропадает/короче, остальное живо.
- **Планировщик в 00:00 МСК**: фоновая задача должна корректно переживать отмену на shutdown и ошибки; в тестах — подменяемое время, без sleep-ов; на проде — запас по памяти (резолв 100 строк concurrency 6, как импорт; делаем один раз в сутки).
- **Жанровый профиль холодный**: первый заход после деплоя может быть дольше (резолв жанров/релизов), кэш минутный/часовой; ошибки отдельных артистов не роняют полки; если полок мало — дефолты.
- **Дедуп альбомов**: слишком широкие/узкие core-токены могут схлопнуть лишнее или не схлопнуть дубль; закрывается тестами на реальных названиях T.A.T.U./ремастеров; откат — вернуть SQL без дедупа.
- **Клиентская очередь `Favorites`**: дубли id в очереди — легально по дизайну (`uid` уникален), но надо проверить `removeQueueItemByUid`/сохранение/восстановление и remote control; закрывается тестами и smoke; откат — убрать ветку `Favorites` из `QueueCore` (очередь просто перестанет зацикливаться).
- **Удаление миксированных строк**: удаляем только имя `NaviCloud Mix`; если у пользователя был свой плейлист с таким именем — маловероятно, но это явное решение Demer; бэкап БД перед деплоем штатный.
- **Откат целиком**: сервер — убрать `/api/home`/роут, вернуть старые `getAlbumList2`/`getArtists`/`getArtist` (старые SQL уже в истории), `charts.py`/`home.py` изолированы; таблиц/миграций нет, данные не портятся. Клиент — откат коммита клиента (контекст `Favorites`, экраны).
