# Статистика прослушивания в клиентах — design

**Goal:** отдельный экран «Статистика прослушивания» в настройках Android/Windows, который
показывает личные часы, топ жанров/артистов/треков, активность и изменение предпочтений
без сырых 30-секундных записей на сервере.

**Non-goals:** выравнивание громкости, любимый день/час, веб-страница статистики,
отдельный «Wrapped» раз в год, хранение honest seconds в долговременной таблице.

**Approach:** сервер ведёт постоянный дневной агрегат `stats_daily` (одна строка на
пользователя + день + трек). Засчитывается прослушивание, если трек реально играл ≥30 с;
часы приближаются длительностью трека из каталога. Отдельный `GET /api/stats/me` отдаёт
сводку за календарные неделю/месяц/год по МСК и сравнение с предыдущим отрезком.

**Current state:** `listens` (`core/app/listens.py`) хранит реальные секунды, но чистится
через 30 дней; `plays` живёт 180 дней и не годится для часов/жанров. `GET /api/admin/stats`
— только для владельца и только общая сводка. В KMP-клиентах экрана статистики нет.

## Решения из brainstorming

- Прочтение засчитывается при ≥30 с воспроизведения (скипы меньше — мимо).
- Один переключатель периода «Неделя / Месяц / Год», календарные периоды по МСК.
- Блоки: сводка (часы, уникальные треки, артисты), топ жанров, топ артистов, топ треков,
  активность по дням (для года — по месяцам), изменение предпочтений. Любимый день/час не
  делаем. Уникальные треки — да.
- Хранение: `stats_daily` 400 дней, старше — сворачивается в `stats_monthly` навсегда;
  сырой `listens` остаётся с окном 30 дней.
- Миграция best-effort заполняет историю: последние 30 дней из `listens`, 30–180 дней из
  `completed`-строк `plays` без двойного счёта.
- Блок изменений показывает и сдвиги долей жанров, и новых артистов в топе.
- Выкатка: после зелёных тестов коммит, деплой на VPS и публикация обновлений клиентов.

## Модули и границы

### Сервер

`core/app/stats.py` — новый глубокий модуль без сети:

- константы `MIN_PLAY_SECONDS = 30`, `DAILY_KEEP_DAYS = 400`, `MONTHLY_TABLE`;
- `record_play(conn, user_id, track_id, *, moment=None, seconds_fallback=None)` — upsert
  `stats_daily`: день по МСК (`datetime(played_at, '+3 hours')`-логика), `plays += 1`,
  `seconds += COALESCE(tracks.duration, fallback)`; отсутствующий `track_id` игнорируется;
- `rollup(conn, *, now=None)` и `maybe_rollup(conn, *, now=None)` — переносит строки
  `stats_daily.day < today_msk - 400 дней` в `stats_monthly` (`INSERT ... ON CONFLICT DO
  UPDATE plays = plays + excluded.plays, seconds = seconds + excluded.seconds`) и удаляет
  их; флаг дня в `meta` (`stats_rolled_day`) делает вызов дешёвым и идемпотентным;
- `summary(conn, user_id, period, *, now=None)` — чистая сборка ответа:
  - `period` ∈ `week|month|year`; календарный период по МСК: неделя с понедельника, месяц с
    1-го числа, год с 1 января; конец — сегодня; предыдущий период — тот же отрезок по числу
    дней (например, 1–22 декабря против 1–22 ноября);
  - `summary`: `seconds`, `minutes`, `plays`, `unique_tracks`, `unique_artists`;
  - `top_genres`: доля по секундам, `share`, `delta_share` к прошлому периоду;
  - `top_artists`: `artist_id`, `name`, `cover_art` (= artist id для `getCoverArt`),
    `plays`, `seconds`;
  - `top_tracks`: `track_id`, `title`, `artist`, `artist_id`, `cover_art` (= track id),
    `duration`, `plays`, `seconds` — достаточно для `Song`-карточки и запуска плеера;
  - `activity`: точки по дням (week/month) или месяцам (year) с нулями;
  - `changes`: `genres` (топ сдвигов `delta_share`), `new_artists` (артисты текущего топа,
    которых не было в предыдущем топе).

Жанры считаются эффективным primary-жанром трека: свои строки `track_genres` (primary leaf,
иначе первый leaf/umbrella), если их нет — `artist_genres`, иначе метка «Без жанра». Для
пакетного чтения в `core/app/track_genres.py` добавляется функция
`effective_primary_genres(db_or_conn, track_ids)` (или conn-вариант), покрытая тестом.

`core/app/db.py`: `SCHEMA_VERSION = 15`; `_STATS_TABLE_STATEMENTS` добавляются в `SCHEMA` и
в `MIGRATIONS[15] = list(_STATS_TABLE_STATEMENTS) + [_backfill_stats]`.

Таблицы:

```sql
CREATE TABLE IF NOT EXISTS stats_daily (
    user_id  TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    day      TEXT NOT NULL,                -- YYYY-MM-DD по МСК
    track_id TEXT NOT NULL,
    plays    INTEGER NOT NULL DEFAULT 0,
    seconds  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day, track_id)
);
CREATE INDEX IF NOT EXISTS idx_stats_daily_day ON stats_daily(day);

CREATE TABLE IF NOT EXISTS stats_monthly (
    user_id  TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    month    TEXT NOT NULL,                -- YYYY-MM
    track_id TEXT NOT NULL,
    plays    INTEGER NOT NULL DEFAULT 0,
    seconds  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, month, track_id)
);
```

`_backfill_stats(conn)` best-effort: если `meta['stats_backfill_v1']` уже есть — выходит;
иначе из `listens` за 30 дней группирует пакеты в сессии (смена трека, `completed=1` или
пауза >5 минут закрывает сессию), засчитывает сессии с суммой ≥30 с; из `plays` с
`completed=1` и возрастом 30–180 дней добавляет по одному прослушиванию (длительность из
`tracks`, иначе 0). После прохода пишет флаг в `meta`.

Сбор в `core/app/routes/usage.py`: `ListenBody` получает `qualified: bool = False`;
после успешного `listens.record`, если `qualified` и `track_id`, вызывается
`stats.record_play` в том же `conn` (ошибку записи статистики логируем, но не роняем ответ).
В `core/app/routes/annotation.py`: `scrobble(submission=true)` для клиентов без
`reportsTime` и `_close_previous_phone_play` при `listened >= 30` вызывают
`stats.record_play`. Новый роут:

```
GET /api/stats/me?period=week|month|year
```

возвращает плоский JSON (`{"status": "ok", ...}` как `/api/home`), `user_id` только из
`current_user`; неизвестный период — ошибка кода 10.

`core/app/main.py`: в lifespan вызывается `stats.maybe_rollup` (ошибки логируются, старт не
падает).

### Клиенты

Сбор:

- `client/shared/.../playback/ListenMeter.kt`: `ListenPacket` получает `qualified: Boolean
  = false`; метр копит `sessionSeconds` (не сбрасывается на pause/flush, сбрасывается на
  `switchTo`), при отправке пакета ставит `qualified = true` один раз, когда сумма сессии
  ≥30 с и трек не помечен как незавершённое превью через `end(false)`; после успешной
  отправки флаг не повторяется.
- `core/web/listen.mjs` — то же поведение для веба; `core/web/sw.js` поднимает версию
  оболочки, `README`/`STATUS` обновляются по факту.
- `ListenRequest` и `DmuApi.submitListen` пересылают `qualified`; `PlayerPorts.reportListen`
  получает параметр `qualified` (обновить Android `PlaybackService`, desktop
  `MpvPlayerController` и тестовые фейки).

Экран:

- `client/shared/src/main/kotlin/com/ozgen/navicloud/core/network/dto/StatsDtos.kt` — DTO
  ответа с дефолтами и `failed`;
- `DmuApi.stats(period)`, `MusicRepository.stats(period, force)` — маппинг в доменные
  модели, кеш `cached("stats:<period>", TTL_STATS, force)` (офлайн — последний кеш);
- `StatsScreen.kt` + `StatsViewModel` в `client/sharedUi/.../ui/screens/stats/`:
  заголовок с кнопкой «назад», чипы периода, карточки сводки, донат жанров (Canvas),
  топ артистов (клик → `artist/{id}`), топ треков (клик → запуск списка через
  `PlayerController.play`), график активности, блок изменений (сдвиги жанров + новые
  артисты). Цвета только из `MaterialTheme`/текущей темы, без новых зависимостей;
- маршрут `composable("stats")` в `NaviCloudRoot.kt`;
- пункты «Статистика прослушивания» в `ServersScreen.kt` (Android) и `DesktopSettings.kt`
  (Windows) в секции библиотеки рядом с импортом;
- тексты в `client/shared/src/main/i18n/{keys,en,tr,de,ru}.json` (keygen `genI18n`).

## Поток данных

1. Клиент играет трек; `ListenMeter`/`listen.mjs` считают реальное медиавремя сессии.
2. На 30-й секунде (или позже, в ближайшем пакете) пакет `/api/listens` получает
   `qualified=true`; сервер пишет `listens` и вызывает `stats.record_play` → upsert в
   `stats_daily` за день по МСК с длительностью трека из каталога.
3. Сторонние Subsonic-клиенты попадают в статистику через `scrobble(submission=true)` или
   закрытие предыдущего телефонного скролла при ≥30 с; нативные клиенты с
   `reportsTime=true` не двоятся.
4. `GET /api/stats/me` читает `stats_daily` за выбранный и предыдущий отрезок, джойнит
   каталог и жанры, считает доли/дельты/уникальные значения и рисует в UI.
5. `maybe_rollup` раз в сутки переносит устаревшие дневные строки в месячные.
6. Миграция v15 заполняет историю из существующих `listens`/`plays` и ставит флаг в `meta`.

## Отказы и края

- Нет `track_id` — статистика не пишется; нет длительности — берутся секунды пакета/0.
- Ошибка записи статистики не ломает `listens`/воспроизведение (лог, best-effort).
- Пустая статистика — пустое состояние; нет прошлого периода — блок изменений скрыт.
- Старый сервер + новый клиент: `qualified` игнорируется, `/api/stats/me` даёт ошибку
  экрана «Повторить». Новый сервер + старый клиент: старые нативные не попадают в новую
  статистику до обновления (их `reportsTime=true` не даёт двойного счёта).
- Офлайн — последний кеш, без кеша понятная ошибка; отдельного офлайн-буфера нет.
- Все дни по МСК (+3); сравнение с прошлым отрезком той же длины.
- Миграция идемпотентна через `meta`, свёртка транзакционная; сырые 30-секундные записи
  по-прежнему удаляются через 30 дней.

## Тесты

- `core/tests/test_stats.py`: границы периодов и прошлого отрезка; `record_play` (upsert,
  МСК-день, fallback длительности, чужой пользователь); `summary` (пусто, топы, жанры с
  fallback, уникальные, активность с нулями, сдвиги жанров, новые артисты); `rollup`
  (перенос, сумма, идемпотентность, окно 400 дней); `effective_primary_genres`.
- `core/tests/test_stats_routes.py`: `POST /api/listens` с/без `qualified`; `GET
  /api/stats/me` требует вход, валидирует период, изолирует пользователей, отдаёт DTO для
  карточек; `scrobble` стороннего учитывается, `reportsTime=true` не двоится.
- `core/tests/test_db.py` (или отдельный): миграция v14→v15 создаёт таблицы и backfill из
  `listens`/`plays` без двойного счёта, повтор не дублирует.
- `core/web/tests/listen.test.mjs`: `qualified` один раз после 30 с, не на скипе, сброс на
  смене трека; обновить `sw`-тест при смене версии.
- `client/shared` тесты: `ListenMeterTest` (30 с, фрагменты, сброс, один раз, превью),
  `StatsDtos`/маппинг, `ListenRequest` с `qualified`.
- Команды: `pwsh -File scripts/test.ps1`; `client\gradlew.bat :shared:test :desktop:test`;
  сборки APK/десктопа.

## Риски и откат

- Бэкфилл на большой базе идёт одним проходом в транзакции; при ошибке миграция
  откатывается. Изменение аддитивное: старый код совместим с новыми таблицами.
- Доля «Без жанра» может быть заметной, пока `track_genres` неполный — показываем честно.
- 30-секундное превью не должно засчитываться (тест на `end(false)`).
- Нагрузка: один upsert на засчитанный трек + один SELECT на экран; для 100 пользователей
  это десятки МБ/год и миллисекунды на SQLite.
- Откат: скрыть/очистить `stats_daily`/`stats_monthly` без потери `listens`, `likes`, волны.
