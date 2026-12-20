# Дедупликация треков и тринарные лайки — tasks

Дизайн: [2026-12-20-track-dedup-design.md](2026-12-20-track-dedup-design.md).

### T1 — Модуль сравнения треков

**Goal:** чистые функции ключа и совместимости песен доступны остальному коду.
**Touch:** create `core/app/matching.py`, `core/tests/test_matching.py`; modify `core/app/wave.py` (импорт правил версий из `matching`).
**Done when:**
- [x] `track_key` нормализует регистр, `ё→е`, пунктуацию, пробелы; снимает `(Remastered)`, `(Live)`, `- Radio Edit`; `(Krot Remix)` остаётся отдельным.
- [x] `duration_match`: `263/231` совпадают; ровно `+45 с` и `+15%` совпадают, на секунду больше — нет; `NULL` у любого — совпадают.
- [x] `canonical_rank` упорядочивает по связям, файлу, дате, id.
**Verify:** `pytest core/tests/test_matching.py -q` → all passed.
**Depends on:** —
**Risk / rollback:** правила версий перенесены из `wave.py` без изменения поведения; удалить новый модуль и вернуть импорт.

### T2 — Схема v12, миграция и бэкап

**Goal:** существующие дубли всех пользователей слиты в каноны, старые id ведут на канон.
**Touch:** modify `core/app/db.py`, create `core/tests/test_migration_v12.py`.
**Done when:**
- [x] перед v12 создаётся `dmu.db.pre-v12-*`; свежая схема содержит `track_keys`, `track_aliases`.
- [x] кластеры по ключу+окну длительности сливаются: канон по связям, like/dislike по времени (равенство → дизлайк), plays/listens/playlist_items/sources/source_streams/track_blobs/jobs перенесены, плейлисты схлопнуты, alias'ы записаны, дубли удалены.
- [x] `PRAGMA foreign_key_check` пуст; повторный запуск миграции ничего не меняет.
**Verify:** `pytest core/tests/test_migration_v12.py -q` → all passed.
**Depends on:** T1
**Risk / rollback:** миграция необратима без бэкапа; при ошибке SAVEPOINT откатывается.

### T3 — Канонический резолвер карточек

**Goal:** `ensure_track` возвращает существующий канон вместо создания клона; alias'ы разворачиваются.
**Touch:** modify `core/app/tracks.py`, `core/tests/test_tracks_identity.py`.
**Done when:**
- [x] карточка с другим Deezer-id той же песни возвращает id существующего канона и не вставляет строку.
- [x] карточка с длительностью вне окна/другим артистом/ремиксом создаёт отдельный трек.
- [x] `resolve_track_id` разворачивает alias; `track_keys` заполнены/обновлены.
**Verify:** `pytest core/tests/test_tracks_identity.py -q` → all passed.
**Depends on:** T2
**Risk / rollback:** lock вокруг резолва; при откате вернуть прямую вставку.

### T4 — Поиск показывает лайкнутый канон

**Goal:** `search3` при совпадении с лайкнутым треком отдаёт его карточку со `starred`, без клона в БД.
**Touch:** modify `core/app/routes/lists.py`, `core/tests/test_search3.py`.
**Done when:**
- [x] лайкнутый импортированный трек находится по запросу с другим Deezer-id: один результат, `starred` заполнен, число строк `tracks` не выросло.
- [x] дубли Deezer-выдачи, сводящиеся к одному канону, показываются один раз.
**Verify:** `pytest core/tests/test_search3.py -q` → all passed.
**Depends on:** T3
**Risk / rollback:** старые тесты выдачи сохраняют формат `Child`.

### T5 — Тринарные лайки на всех точках записи

**Goal:** одна песня не получает второй лайк; like/dislike взаимно исключающие.
**Touch:** create `core/app/reactions.py`, modify `core/app/routes/api.py`, `core/app/routes/annotation.py`, `core/tests/test_ternary_likes.py`.
**Done when:**
- [x] `/api/want`, импорт и `/rest/star` на клон лайкают существующий канон, не создавая второй трек/лайк/job.
- [x] `star` снимает дизлайк, `dislike` снимает лайк, `unstar`/`undislike` → нейтрально.
- [x] alias из старого id разворачивается в этих точках.
**Verify:** `pytest core/tests/test_ternary_likes.py -q` → all passed.
**Depends on:** T3
**Risk / rollback:** старые строки likes/dislikes до миграции разрулит v12.

### T6 — Волна, альбом, артист, главная отдают канон

**Goal:** ни одна поверхность каталога не создаёт клон и не отдаёт его id.
**Touch:** modify `core/app/wave.py`, `core/app/catalog.py`, `core/app/home.py`, `core/app/routes/browsing.py`, `core/app/routes/player.py`, `core/app/routes/media.py`, tests.
**Done when:**
- [x] `persist_tracks` возвращает map raw→canonical; `to_song`/выдача используют канонический id.
- [x] страница альбома показывает треки открытого издания с id канона и метаданными канона.
- [x] `stream`/`getSong`/`scrobble` с alias-ids работают по канону.
**Verify:** `pytest core/tests/test_canonical_surfaces.py -q` → all passed.
**Depends on:** T3
**Risk / rollback:** изменение формы `persist_tracks` — поправить все вызовы; откат файлов.

### T7 — Полный прогон и smoke

**Goal:** весь набор зелёный, живой сценарий «Три полоски» подтверждён.
**Touch:** tests/docs при необходимости.
**Done when:**
- [x] `pwsh -File scripts/test.ps1` → все тесты зелёные, число названо.
- [x] ручной smoke: поиск «три полоски» содержит лайкнутый трек со сердечком, повторный лайк не плодит копию.
**Verify:** `pwsh -File scripts/test.ps1` → exit 0.
**Depends on:** T1–T6
**Risk / rollback:** —
