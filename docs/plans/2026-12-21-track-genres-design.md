# Жанры по трекам из нескольких источников — design

**Goal:** поднять точность вкуса и волны и убрать пустые жанры у нишевых
артистов: вести жанры/поджанры на уровне трека из нескольких источников
(Deezer-альбом, YouTube-метаданные, поведенческая графа YouTube, MusicBrainz
как последний fallback), копить сырые метаданные источников и дать
пользователю выбор жанра и поджанра с главной через волну.

**Non-goals:** второй каталог треков (канон — Deezer); свободные теги как
жанры в UI; отказ от MusicBrainz совсем; ML/эмбеддинги/анализ звука; веб-PWA;
запись жанра в ID3 файла (TCON) в этом срезе; хранение аудио на VPS.

**Approach:** словарь Demer (30 листьев / 9 зонтиков) остаётся один в
`core/app/genres.py`. Поверх `artist_genres` появляется per-track слой:
`core/app/track_genres.py` хранит сырые метаданные источников (`track_sources`)
и нормализованные строки листьев/зонтиков с источником, весом и первичным
(`track_genres`). Наполняют его воркер (метаданные `yt-dlp`, уже видимые при
скачивании) и фоновый серверный `enrich_loop` (жанр альбома Deezer + YouTube
`yt-dlp --dump-single-json` по лайкнутым и кандидатам пула волны; пользователь
никогда не ждёт сеть). Персональная волна использует per-track жанры как для
вкуса профиля, так и для аннотации кандидатов, но на время пилота переключается
клиентской настройкой (`track_genres=1|0`). На главной жанровая полка — превью
явной волны по зонтику с чипами поджанров; тап по заголовку/чипу запускает
бесконечную волну выбранного уровня без квот 80/20 и без добивки чужими
жанрами. Второй этап — `discovery.py`: миксы/радио и поиск YouTube как
поведенческий источник кандидатов и похожести, только фоном.

**Current state:** метаданные трека — только Deezer (`core/app/catalog.py:1`):
`track_item` не несёт жанра (`catalog.py:119`), `genre: None` в альбомах
(`catalog.py:484`). Жанры есть только на уровне артиста в `artist_genres`
(`core/app/genres.py:608`): Deezer-жанры до 5 альбомов → MusicBrainz
`inc=genres` → `artist_tags`, TTL 30 дней/24 часа, словарь 30 листьев / 9
зонтиков. Звук берётся из HitMo/YouTube: на VPS `yt-dlp -g` возвращает только
URL (`core/app/sources.py:592`), воркер в `resolver.Candidate.from_ytdlp`
оставляет из `entry` только id/title/duration/uploader/url
(`worker/resolver.py:66`), а `library.write_tags` пишет TIT2/TPE1/TALB/TRCK без
TCON (`worker/library.py:54`). В `wave.py` ядро и аннотация кандидатов —
artist-уровень (`wave.py:1153`, `wave.py:1608`), явные режимы — только
`seed`/`seed_track`/`station` (`wave.py:1849`). Главная строит жанровые полки
по 4 зонтикам из Deezer-чартов (`home.py:495`), клиент играет жанровую полку
обычной очередью (`HomeShelves.kt:11`), `PlaybackContext.Wave` умеет только
`seedArtistId/seedTrackId/station` (`PlayerApi.kt:35`). Пул волны ограничен
Deezer-чартами/топами/похожими, поджанр в нём не участвует; отсюда зацикливание
и пустые нишевые жанры. MusicBrainz-теги — community-голосование, а не
поведение; `tags_loop` наращивает `artist_tags` фоном (`main.py:109`).

## 1. Устройство: модули, границы, данные

**Таксономия и нормализация — `core/app/genres.py`.** Справочник
`LEAVES`/`UMBRELLAS`/`LEAF_TO_UMBRELLA` не расширяется автоматически: новый
лист/алиас добавляется вручную с тестом. `normalize()` получает режим
`source="youtube"` (строгое совпадение по целым токенам/фразам словаря;
не-жанровый шум вроде `shorts`, `2026`, `music`, `official` отсекается).
Появляется таблица весов доверия источников: `deezer` (жанр альбома) — 1.0,
`youtube` (тег/маркер поджанра в названии) — 0.4, `musicbrainz` — 0.2;
`artist` — только вычисляемый fallback, не хранится. Существующее поведение
`artist_genres` для artist-уровня не ломается.

**Per-track слой — новый `core/app/track_genres.py` (глубокий модуль).**
Чистая часть: `evidence_from_meta(source, meta) -> list[Evidence]` собирает
листья/зонтики из сырых метаданных источника с учётом словаря и весов;
`merge_evidence(rows) -> TrackGenres` упорядочивает листья и зонтики, ставит
первичный по (вес, приоритет источника, порядок словаря). I/O-часть:
`save_evidence(db, track_id, source, raw_meta)` пишет `track_sources` и
пересчитывает строки `track_genres` одной транзакцией;
`genres_for_track(db, track_id)` и `genres_for_tracks(db, cards, artist_fallback)`
возвращают эффективные жанры: **если у трека есть свои строки — они главные;
если своих строк нет — читается `artist_genres` как fallback с пометкой
`artist`** (Q1=A). `annotate_candidates(...)` навешивает на карточки волны
`leaves`, `umbrellas`, источник/вес; `tracks_with_tag(db, kind, name, limit)`
ищет треки в каталоге по листу/зонтику; `renormalize(db)` пересчитывает
`track_genres` из сохранённого `track_sources.payload` после правки словаря —
без сети.

**Обогащение — новый `core/app/enrich.py` + `core/app/youtube_meta.py`.**
`youtube_meta` — единственная точка похода в YouTube за метаданными: команда
`python -m yt_dlp --dump-single-json --skip-download --no-playlist --no-warnings
--quiet "ytsearch3:<artist> <title>"`, таймаут, разбор JSON; чистая функция
`pick_candidate(entries, artist, title, duration)` отбирает лучшее совпадение по
словам названия/артиста, длительности (окно ±10/60 с) и штрафам/запретам
караоке, минуса, кавера, slowed/reverb/nightcore — по мотивам
`worker/resolver.py`, но без импорта воркера (на прод приезжает только
`worker/hitmo.py`). `fetch_meta(...) -> dict | None` никогда не бросает наружу
и не логирует URL/вывод целиком. `enrich.py` — очередь и цикл:
`enqueue(db, cards, priority)` пишет цели в `track_enrich_queue`;
`enrich_one(db, ...)` берёт одну цель (сначала очередь пула, потом лайкнутые
без свежих данных), получает жанр альбома Deezer (кэш `catalog.deezer`,
`ALBUM_GENRE_TTL`) и метаданные YouTube, вызывает `track_genres.save_evidence`;
`enrich_loop(...)` стартует из `main._lifespan` рядом с
`genres.liked_genres_loop` (`core/app/main.py:109`), уступает
`sources.is_resolving()`, ходит одной целью за раз, ошибки — backoff,
`CanceledError` пробрасывается. `listenbrainz.tags_loop` из lifespan убирается
(Q3=MB-теги демотированы; существующие `artist_tags`/`artist_genres` читаются
как последний fallback).

**Воркер.** `worker/resolver.py`: `Candidate` получает `meta: dict | None`;
`Candidate.from_ytdlp(entry)` складывает туда компактный срез (`id`, `title`,
`uploader`/`channel`, `duration`, `tags`, `categories`, `artist`, `track`,
`album`, `release_date`/`release_year`, `webpage_url`). `worker/main.py`
возвращает `source_meta` в отчёте задания. `api.py`: `JobResult` получает
необязательное `source_meta: dict | None` с валидацией (белый список ключей,
лимиты на длину списков/строк, только JSON-примитивы, общий размер ≤ 32 КБ);
`finish_job` сохраняет `track_sources` и нормализованные `track_genres` без
сети. HitMo-источник отдаёт `source_meta=None` — трек доберётся фоном.

**Схема v13 (`core/app/db.py`, `SCHEMA_VERSION = 13`, миграция аддитивная и
идемпотентная):**

- `track_sources(track_id TEXT NOT NULL, provider TEXT NOT NULL, ref TEXT,
  payload TEXT NOT NULL, fetched_at TEXT NOT NULL DEFAULT (datetime('now')),
  PRIMARY KEY(track_id, provider))` — сырые метаданные источника; без FK: как
  `artist_genres`, строка может появиться у кандидата до `persist_tracks`.
- `track_genres(track_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN
  ('leaf','umbrella')), name TEXT NOT NULL, source TEXT NOT NULL, weight REAL
  NOT NULL, is_primary INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL
  DEFAULT (datetime('now')), PRIMARY KEY(track_id, kind, name, source))` +
  индекс `idx_track_genres_name(kind, name)` для запросов листа/зонтика.
- `track_enrich_queue(track_id TEXT PRIMARY KEY, title TEXT, artist TEXT,
  duration INTEGER, priority INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT
  NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now')),
  last_error TEXT)` — заявки пула волны; чистится по TTL.

Слияние дублей v12 (`db.py:_merge_duplicate_tracks`/`_merge_cluster`,
`tracks.py:_track_links`) дополняется новыми таблицами с `track_id`, чтобы
alias переносил строки на канон; чтения/записи дополнительно прогоняют
`resolve_track_id`.

**Волна и главная.** `core/app/wave.py`:
`wave_for_user(..., genre=None, subgenre=None, track_genres=True)` — новые
явные режимы `mode="genre"` (зонтик) и `mode="subgenre"` (лист) через
`_genre_wave(...)`; персональная волна аннотирует кандидатов через
`track_genres` (Q3=B), профиль вкуса раскладывает действия по per-track
жанрам трека (`history.read_actions`/`likes_as_actions` уже несут `track_id`),
с fallback на artist-жанры; при `track_genres=False` персональная волна идёт
прежним artist-путём (для сравнения). Явные волны по жанру/поджанру всегда
работают по per-track слою с artist-fallback. В ответе `seed.mode` —
`genre`/`subgenre`, `seed.tags` — выбранное имя.
`core/app/home.py`: `_genre_shelf` зовёт тот же билдер явной волны зонтика с
лимитом `GENRE_SHELF_MAX` (превью волны); в полку добавляется
`subgenres: list[str]` — все листья словаря этого зонтика (Q2=A).
Маршруты: `/rest/wave` (`browsing.py:342`) и `/api/wave` (`api.py:216`)
принимают `genre`, `subgenre`, `track_genres`; `/api/home` отдаёт `subgenres`
в полке. `getGenres` пока не трогаем.

**Клиент (Android + desktop, KMP).** `PlaybackContext.Wave` получает nullable
`genre: String?` и `subgenre: String?` (старые поля и сериализация
сохраняются). `HomeShelfDto`/`HomeShelf` получают `subgenres: List<String>`
(по умолчанию пусто); `HomeScreen` рисует чипы поджанров под заголовком
полки; тап по заголовку играет волну `Wave(genre=umbrella)`, тап по чипу —
волну `Wave(subgenre=leaf)` (свежий кусок через `waveChunk`, затем play);
игра с превью полки сразу задаёт контекст `Wave(genre=...)`, чтобы дозаправка
держала жанр. `HomeShelves.homeShelfPlaybackContext`: `genre:*` → 
`Wave(genre=shelf.genre)` вместо `AllSongs`. `SubsonicApi.getWave`,
`MusicRepository.wave/waveChunk`, `QueueCore.fetchContinuation` пробрасывают
`genre`/`subgenre`; `PlaybackRules` не меняется — wave остаётся endless,
дозаправка держит контекст. `waveNote` показывает `seed.tags` (выбранный
жанр/поджанр).

**Переключатель пилота (Q6).** В `shared` — маленький порт
`WaveGenresSettings { val trackGenresEnabled: Flow<Boolean> }` по образцу
`LyricsSettings` (`shared/.../data/SharedPorts.kt:29`). Android:
`SettingsRepository` (DataStore-ключ `track_genres_wave`, по умолчанию `true`)
+ `Switch` в настройках (`ServersScreen.kt`/её settings-секция); desktop:
`DesktopPrefs`/`DesktopPorts.kt` + `Switch` в `DesktopSettingsScreen`
(`DesktopSettings.kt:370`). `MusicRepository` читает флаг и передаёт
`track_genres=true|false` в каждый `wave`/`waveChunk` запрос; переключатель
влияет на следующий запрос/refresh волны. Когда пилот докажет себя, дефолт
остаётся `true`, переключатель убирается из обоих UI (сервер по-прежнему
принимает параметр, дефолт при отсутствии — `true`), а старые сборки не ломаются:
его игнорируют, получая новый режим.

**Этап B — `core/app/discovery.py`.** Поведенческая графа YouTube:
`torch` не нужен; `yt-dlp` умеет flat-выгрузку микса/радио
(`https://www.youtube.com/watch?v=<id>&list=RD<id>`) и `ytsearch`, без
скачивания. Функции `related_for_track(db, track)` (Mix/радио по сохранённому
в `track_sources` видео-id; если id нет — добор фонового поиска) и
`search_tag(db, tag)` (поиск «<лист> mix/playlist») возвращают имена
(artist+title), которые резолвятся через `catalog.search`/Deezer и
аннотируются `track_genres`; результаты кэшируются в `catalog_cache`
(отдельные ключи `yt:mix:*`, `yt:tag:*`, TTL 7 дней), только фон, в запросе
не ждём. Миксы дают похожесть/добор пула, поиск — наполнение тонких листьев;
существующие ListenBrainz/Deezer related остаются.

## 2. Поток данных

**Скачивание лайкнутого (воркер).** `/api/want` создаёт трек и задание
(`api.py:113`). Воркер выбирает кандидата; `Candidate.from_ytdlp` сохраняет
срез метаданных. `process` отдаёт `source_meta`; `finish_job` валидирует его,
пишет `track_sources(provider="youtube")`, вызывает
`track_genres.save_evidence`, ставит/снимает цель очереди. Для HitMo
`source_meta` отсутствует — трек попадает в очередь фонового добора.
Музыкальный файл и ID3-теги не меняются (TCON вне среза).

**Фоновая цель (`enrich_one`).** Выбор: сначала `track_enrich_queue` (свежие
кандидаты пула, приоритет выше у лайкнутых/релевантных), затем лайкнутые треки
без свежих `track_sources`/`track_genres` (SQL по `likes` + отсутствие строки
или `fetched_at` старше TTL). Шаг: (1) если известен `album_id`, взять жанры
альбома Deezer через `catalog.deezer("/album/{id}")` (кэш на 30 дней) и
записать evidence `source="deezer"`; (2) если нет свежих YouTube-метаданных —
`youtube_meta.fetch_meta(artist, title, duration)` (одна цель за раз,
таймаут, перед вызовом проверка `sources.is_resolving()` — если человек ищет
трек, цикл ждёт); (3) `save_evidence` пишет `track_sources` +
`track_genres` (все совпавшие листья/зонтики, веса, первичный); (4) удалить
строку очереди / обновить `fetched_at`; при ошибке — `attempts+1`,
`last_error` (тип, не сырой вывод) и backoff в памяти/в очереди. TTL:
`track_sources` положительный 30 дней, пустой результат YouTube — 7 дней;
`track_enrich_queue` старше 7 дней чистится. MusicBrainz для track-genre не
вызывается: если у трека нет ни Deezer-альбома, ни YouTube-данных и нет
`artist_genres`, `genres_for_track` честно пуст; MB-ответы остаются через
существующий `artist_genres` fallback с низкой ролью.

**Чтение в запросе.** `/rest/wave`, `/api/wave`, `/api/home`:
`wave_for_user` строит пул, аннотирует кандидатов из локальных
`track_genres`/`artist_genres` (сеть не ждём), недостающие карточки кладёт в
`track_enrich_queue` (после чего ответ не меняется) и возвращает результат;
`_wave_result` (`browsing.py:404`) делает `persist_tracks` → карточки.
`to_song` контракт не меняется (жанры доступны внутренне и через новый
контекст/полку; отдельный показ тегов на карточках — не в этом срезе).

**Персональная волна.** `read_history` и `_actions` как раньше; при
`track_genres=True` `_personal_wave` строит `tags_by_artist` с учётом
per-track жанров действий (Q3=B) и аннотирует кандидатов per-track
жанрами/fallback; `mix.compose` и квоты 80/20 не меняются. При
`track_genres=False` всё как до изменений (artist-уровень) — честное A/B.

**Явная волна по зонтику (`mode="genre"`).** Пул: Deezer-жанровые чарты
`UMBRELLA_DEEZER_GENRES[umbrella]` (лимиты расширения из
`CORE_CHART_LIMITS`), топы представителей этого зонтика из вкуса, похожие
артисты с фильтром по зонтику, старые хиты/чарт — отфильтрованные по
эффективному зонтику кандидата; свежие релизы любимых в зонтике. Кандидат
считается «своим», только если его эффективный зонтик (per-track, иначе
artist) пересекает выбранный; никакого 20% исследования. Фильтры прежние:
лайкнутое/игранное 14 дней/дизлайки/заглушённые/`exclude`, ≤2 с артиста, не
два подряд; ошибка каталога — `CatalogError`, честно короткий/пустой список
без чужих жанров. Недостающие карточки — в очередь обогащения.

**Явная волна по листу (`mode="subgenre"`).** Кандидаты: (1) треки каталога с
листом в `track_genres` (через `tracks_with_tag`, с теми же фильтрами);
(2) топы артистов, у которых лист есть в `artist_genres`/`track_genres`;
(3) Deezer-чарты/топы зонтика, отфильтрованные по листу после аннотации;
(4) после этапа B — `discovery.search_tag`/`related_for_track` → резолв в
Deezer → проверка листа. Всё только выбранный лист; пустой/тонкий результат
не добивается зонтиком или соседями (Q5=A): возвращаем сколько есть, пустой
честно, а добор идёт фоном. `seed.mode="subgenre"`, `seed.tags=[leaf]`.

**Главная.** `_genre_profile` (топ-4 зонтика вкуса или дефолты) без изменений;
для каждого зонтика `_genre_shelf` вызывает тот же `_genre_wave`-билдер с
лимитом 12 и отдаёт `subgenres` = `[leaf for leaf in LEAVES if
LEAF_TO_UMBRELLA[leaf] == umbrella]`; ответ кэшируется 6 часов как раньше.
Клиент: полка показывает превью и чипы; тап по чипу запрашивает свежий
`/rest/wave?subgenre=...&count=50` (через `MusicRepository.waveChunk`) и
стартует `PlaybackContext.Wave(subgenre=...)`; тап по заголовку/треку полки
играет с контекстом `Wave(genre=...)`; продолжение шлёт тот же `genre`/
`subgenre` и `exclude` (окно 200), как сейчас в `WaveQueuePolicy`.

**Этап B в потоке.** `discovery` вызывается только из фоновых циклов и
`_genre_wave` при расширении пула (когда локальных кандидатов мало): результат
кэшируется, имена резолвятся через Deezer, аннотируются и добавляются в пул;
ответ первого запроса не блокируется (используется то, что уже в кэше, а
добор ставится фоном). `track_sources` уже хранит `video_id`, поэтому Mix
запрашивается без повторного поиска YouTube для воркер-скачанных треков.

## 3. Отказы и совместимость

- **Deezer недоступен** для жанра альбома → evidence от Deezer не пишется,
  трек остаётся на YouTube/artist fallback, повтор позже; существующее
  правило ошибки каталога в сборке пула сохраняется (`CatalogError`, а не
  тихая пустота).
- **YouTube молчит/капча/таймаут** → `fetch_meta` возвращает `None`, факт не
  пишется, цель уходит в backoff; пользователь ничего не ждёт; в лог только
  тип ошибки, без подписанных URL и вывода процесса.
- **Мусор/перебор `source_meta`** от воркера → валидатор Pydantic режет
  незнакомые ключи, длины и общий размер; кривое задание не ломает
  `finish_job`.
- **Шумные теги** → в `track_genres` попадает только словарь Demer; сырьё
  остаётся в `track_sources.payload` для аудита и `renormalize()`; веса
  источников и primary по приоритету; чужие зонтики не появляются из
  незнакомых тегов.
- **Пустой/тонкий лист** → честный короткий/пустой ответ (Q5=A), в очередь
  поставлено обогащение; на клиенте пустой ответ не стартует плеер и
  показывает сообщение; чужими жанрами/зонтиками не добиваем.
- **Alias'ы после v12-слияния** → чтения/записи через `resolve_track_id`,
  слияние переносит строки новых таблиц; строки очереди без FK переживают
  рестарт и чистятся по TTL.
- **Рестарт/отмена** → очередь в SQLite, недоделанная цель повторится;
  `enrich_loop` отменяется штатно, как соседние циклы; сеть/подпроцесс вне
  транзакций и event loop.
- **Старые клиенты/серверы** → новое поле `subgenres` старые клиенты
  игнорируют (`ignoreUnknownKeys`), новый клиент со старым сервером получает
  личную волну (лишние query-параметры игнорируются); `PlaybackContext.Wave`
  новые поля nullable — сериализация remote control/restore совместима.
- **Выключенный переключатель** (`track_genres=false`) → персональная волна
  идёт старым artist-путём; явные жанровые волны/полки остаются доступны,
  потому что они и есть новая функция.

## 4. Тесты

Сеть в тестах не трогается: `yt-dlp` — подменённый подпроцесс/функция,
Deezer — фейковый `catalog.deezer`, время подменяется, `sleep` нет.

**Уровень 2 (очередь, сроки, гонки):** `core/tests/test_enrich.py` — очередь
и приоритеты (пул раньше лайкнутых), backoff после сбоя, TTL/протухание
положительного и пустого ответа, одна цель за раз, уступка
`sources.is_resolving()`, отмена цикла, рестарт без потери очереди, prune
очереди; `test_migration_v13.py` — идемпотентность, совпадение `shape` свежей
и мигрированной базы, перенос строк `track_sources`/`track_genres` при
слиянии дублей v12 и чтение по alias; тесты кэша/пересчёта `renormalize` с
фиксированным временем. Красные тесты первыми: повтор после сбоя YouTube и
потеря жанра после alias.

**Уровень 1 (чистые функции и HTTP):** `test_genres.py` — режим
`source="youtube"` (точные теги, шум, русские алиасы, границы слов);
`test_track_genres.py` — сбор evidence, веса, primary, несколько листьев,
приоритет per-track над artist (Q1), fallback на artist, пересчёт из сырья;
`test_youtube_meta.py` — `pick_candidate` (артист/название/длительность, отказ
караоке/каверу/минусу/slowed), таймаут/битый JSON; `test_wave_tag.py` и
`test_wave_genres.py` — явная волна по зонтику и листу: только выбранное,
никаких чужих, фильтры/`exclude`, пустой лист, `seed.mode/tags`, per-track
вкус профиля при `track_genres=true` и откат к старому при `false`;
`test_home.py` — полка = превью волны, `subgenres` из словаря; `test_jobs.py`
— `source_meta` сохраняется/валидируется/обрезается; `worker/tests/
test_resolver.py`, `test_worker.py` — `Candidate.from_ytdlp` несёт метаданные,
`process` отдаёт `source_meta`. Клиент: `HomeShelvesTest` (контекст полки
`Wave(genre=...)`, `subgenres`), `WaveChunkTest`/`QueueCore` (параметры
`genre`/`subgenre`/`track_genres` доходят и держатся в дозаправке),
`WaveNote`/сериализация `PlaybackContext`, тест переключателя настроек.

**Уровень 0 (сборка/ручная приёмка):** `pwsh -File scripts/test.ps1`,
`client\gradlew.bat :shared:test :desktop:test`, компиляция
`:app:compileDebugKotlin`; ручной smoke на десктопе и телефоне: чипы на
главной, запуск волны по зонтику и листу, дозаправка не уезжает в другой
жанр, пустой лист показывает сообщение, переключатель в настройках меняет
персональную волну.

## 5. Риски и откат

- **Шумные YouTube-теги** — главный риск точности: лечится строгим словарём,
  весами, primary по приоритету, сырьём для аудита и `renormalize()`;
  Deezer-альбом перекрывает шумный тег, artist fallback — только когда своих
  строк нет.
- **Нагрузка VPS и капча:** yt-dlp медленный (13–21 с на поиск) на 2 vCPU/2
  ГБ; поэтому только фон, одна цель за раз, уступка живому клику
  (`sources.is_resolving()`), таймаут, TTL 30/7 дней, при капче длинный
  backoff; очередь ограничена приоритетами, аудио на VPS не появляется.
- **Квота Deezer:** жанр альбома кэшируется по альбому на 30 дней, веерных
  запросов из пользовательского запроса нет.
- **Рост базы:** несколько строк на трек (3–8), один индекс; аудио как не
  было, так и нет; очередь чистится по TTL.
- **Смена словаря:** сырьё в `track_sources` позволяет пересчитать
  `track_genres` без сети (`renormalize`), отдельной командой/фоном.
- **Откат:** миграция v13 только добавляет таблицы и не переписывает данные;
  откат кода оставляет их лежать, как `artist_genres` в прошлой волне; данные
  пользователей не мигрируются. Переключатель в настройках — мягкий откат
  персональной волны без деплоя; после снятия переключателя серверный дефолт
  `true` и параметр совместимости остаются.
- **Веб-PWA** остаётся без новых чипов/переключателя (техдолг), серверные
  изменения его не ломают.

## 6. Согласованные решения

1. Per-track жанры главнее artist-жанров, если есть строки трека; artist —
   только fallback (Q1=A).
2. На полке главной чипы показывают все листья словаря, входящие в зонтик;
   пустой лист не подменяется (Q2=A, Q5=A).
3. Вкус профиля: действия раскладываются по per-track жанрам трека, если они
   есть, иначе по artist-жанрам (Q3=B).
4. Discovery этапа B: Mix/радио YouTube приоритетнее поиска, плюс поиск по
   запросу листа; ListenBrainz/Deezer related остаются (Q4=C).
5. Пилот персональной волны: клиентский переключатель в настройках
   (DataStore/DesktopPrefs) передаёт `track_genres=1|0` в волну для
   сравнения; по умолчанию включён; когда станет ясно, что работает хорошо,
   переключатель убирается из UI, а per-track остаётся включённым у всех
   (Q6, уточнено Demer 2026-12-21).
6. Канон — Deezer и один каталог; источники только обогащают трек. Музыка
   берётся из HitMo/YouTube как раньше; воркер отдаёт уже видимые метаданные
   yt-dlp, сервер добирает фоном; MusicBrainz — последний fallback.
