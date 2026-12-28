"""SQLite: схема и доступ. Без ORM — на слабом VPS лишние зависимости ни к чему."""

from __future__ import annotations

import json
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

from . import matching

# Пользователи и сессии: таблицы общие для свежей схемы и для миграции v3→v4,
# поэтому DDL живёт в одном месте, а не копией в двух. Храним списком готовых
# операторов: миграция выполняет их по одному, без `executescript` (тот делает
# неявный COMMIT и выбивает нас из SAVEPOINT).
_USER_TABLE_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id                    TEXT PRIMARY KEY,
        username              TEXT NOT NULL COLLATE NOCASE UNIQUE,
        display_name          TEXT,
        role                  TEXT NOT NULL DEFAULT 'user',      -- owner | user
        password_hash         TEXT,                              -- scrypt, для веба
        subsonic_password_enc TEXT,                              -- AES-GCM, для p и t+s
        key_version           INTEGER NOT NULL DEFAULT 1,
        created_at            TEXT NOT NULL DEFAULT (datetime('now')),
        last_login_at         TEXT,
        disabled_at           TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id         TEXT PRIMARY KEY,
        user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        kind       TEXT NOT NULL,                                -- web | bearer
        token_hash TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        last_seen  TEXT,
        expires_at TEXT,
        user_agent TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)",
)

_USER_TABLES = "".join(statement.strip() + ";\n" for statement in _USER_TABLE_STATEMENTS)

SCHEMA = _USER_TABLES + """
CREATE TABLE IF NOT EXISTS artists (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    sort_name   TEXT,
    cover_art   TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS albums (
    id          TEXT PRIMARY KEY,
    artist_id   TEXT REFERENCES artists(id) ON DELETE SET NULL,
    name        TEXT NOT NULL,
    year        INTEGER,
    cover_art   TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS tracks (
    id            TEXT PRIMARY KEY,
    album_id      TEXT REFERENCES albums(id) ON DELETE SET NULL,
    artist_id     TEXT REFERENCES artists(id) ON DELETE SET NULL,
    title         TEXT NOT NULL,
    track_no      INTEGER,
    disc_no       INTEGER,
    year          INTEGER,
    duration      INTEGER,
    size          INTEGER,
    suffix        TEXT,
    content_type  TEXT,
    bitrate       INTEGER,
    -- Колонка осталась от первых версий и больше не заполняется: абсолютный путь
    -- с ПК на сервере ничего не значит (decisions.md). Удалим отдельной миграцией.
    path          TEXT,
    is_uncensored INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_tracks_album  ON tracks(album_id);
CREATE INDEX IF NOT EXISTS idx_tracks_artist ON tracks(artist_id);

-- Откуда взят файл: провайдер, ссылка, качество, когда выбран.
CREATE TABLE IF NOT EXISTS sources (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id   TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    provider   TEXT NOT NULL,
    ref        TEXT NOT NULL,
    quality    TEXT,
    picked_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Лайк принадлежит пользователю: у каждого свой набор «хочу офлайн».
CREATE TABLE IF NOT EXISTS likes (
    user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    track_id   TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, track_id)
);
CREATE INDEX IF NOT EXISTS idx_likes_track ON likes(track_id);

CREATE TABLE IF NOT EXISTS plays (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    track_id   TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    played_at  TEXT NOT NULL DEFAULT (datetime('now')),
    seconds    INTEGER,
    completed  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_plays_user ON plays(user_id, played_at);

CREATE TABLE IF NOT EXISTS playlists (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS playlist_items (
    playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    track_id    TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    PRIMARY KEY (playlist_id, position)
);

-- Что лежит офлайн на каждом телефоне и сколько там места.
CREATE TABLE IF NOT EXISTS devices (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name        TEXT,
    last_seen   TEXT,
    free_bytes  INTEGER,
    policy      TEXT
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Кэш ответов каталога: Deezer/Last.fm не надо дёргать на каждый чих.
CREATE TABLE IF NOT EXISTS catalog_cache (
    key        TEXT PRIMARY KEY,
    payload    TEXT NOT NULL,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now'))
);

"""

# Инвайты: открытой регистрации нет, попасть в сервис можно только по ссылке
# от владельца. Код живёт в базе хешем (sha256) — по украденному дампу нельзя
# войти, а сам код показывается один раз при создании.
_INVITE_TABLE_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS invites (
        id         TEXT PRIMARY KEY,
        code_hash  TEXT NOT NULL UNIQUE,                    -- sha256(код), не код
        created_by TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        role       TEXT NOT NULL DEFAULT 'user',             -- owner | user
        max_uses   INTEGER NOT NULL DEFAULT 1,
        uses       INTEGER NOT NULL DEFAULT 0,
        expires_at TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        revoked_at TEXT
    )
    """,
    # Поиск всегда идёт по хешу кода: отдельных индексов под него не нужно,
    # UNIQUE уже создал индекс. А `created_by` нужен: владелец смотрит свои ссылки.
    "CREATE INDEX IF NOT EXISTS idx_invites_created_by ON invites(created_by)",
)

_INVITE_TABLES = "".join(statement.strip() + ";\n" for statement in _INVITE_TABLE_STATEMENTS)

SCHEMA = SCHEMA + "\n" + _INVITE_TABLES

# Кэш прямых ссылок на аудио: сервер не хранит файл, но помнит адрес и срок
# годности. Ключ — (track_id, provider): у одного трека своя ссылка на каждом
# источнике. `url` всегда NOT NULL: строка без ссылки — это не кэш, а мусор.
_SOURCE_STREAM_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS source_streams (
        track_id   TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
        provider   TEXT NOT NULL,                        -- youtube | hitmo
        url        TEXT NOT NULL,
        mime       TEXT,                                 -- audio/mp4 | audio/mpeg
        size       INTEGER,
        bitrate    INTEGER,
        expires_at TEXT,                                 -- NULL — бессрочная ссылка
        last_ok_at TEXT,
        last_error TEXT,
        PRIMARY KEY (track_id, provider)
    )
    """,
)

_SOURCE_STREAM_TABLES = "".join(
    statement.strip() + ";\n" for statement in _SOURCE_STREAM_STATEMENTS
)

# Журнал прослушиваний: сколько человек реально проиграл, а не что играло.
# `plays` кормит волну и живёт 180 дней, здесь — только время и его источник,
# 30 дней. `track_id` без внешнего ключа намеренно: замер должен пережить
# трек, которого ещё нет в каталоге (веб играет превью до резолва).
_LISTEN_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS listens (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        track_id   TEXT,
        played_at  TEXT NOT NULL DEFAULT (datetime('now')),
        seconds    INTEGER NOT NULL,
        completed  INTEGER NOT NULL DEFAULT 0,
        source     TEXT NOT NULL,                        -- web | phone
        device     TEXT                                  -- метка из UA: Android, Windows…
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_listens_user_time ON listens(user_id, played_at)",
    "CREATE INDEX IF NOT EXISTS idx_listens_time ON listens(played_at)",
)

_LISTEN_TABLES = "".join(statement.strip() + ";\n" for statement in _LISTEN_STATEMENTS)

# Рекомендации: метки жанров, «не нравится» и живая сессия волны. Похожесть
# артистов и их идентификаторы в MusicBrainz живут в `catalog_cache` — это кэш,
# а не данные, и отдельной таблицы ему не нужно.
_RECOMMEND_TABLE_STATEMENTS = (
    # До десяти меток артиста одной строкой JSON: таблица на метку была бы в
    # десять раз больше, а по отдельным меткам мы не ищем.
    """
    CREATE TABLE IF NOT EXISTS artist_tags (
        artist_id  TEXT PRIMARY KEY REFERENCES artists(id) ON DELETE CASCADE,
        tags       TEXT NOT NULL,
        fetched_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    # Дизлайк отдельно от лайка: это не «минус лайк», а постоянный запрет.
    """
    CREATE TABLE IF NOT EXISTS dislikes (
        user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        track_id   TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (user_id, track_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_dislikes_track ON dislikes(track_id)",
    # Живой сессии здесь нет намеренно: она не хранится, а каждый раз выводится
    # из `listens` за последние четыре часа. Так нет записи на каждый скроббл,
    # нет расхождения состояния между вебом и телефоном и нечего чистить.
)

_RECOMMEND_TABLES = "".join(
    statement.strip() + ";\n" for statement in _RECOMMEND_TABLE_STATEMENTS
)

# Предпочтения по артисту из меню трека: «чаще этого» и «не играть этого».
# Одна строка на пару (пользователь, артист): режим важнее истории событий.
_ARTIST_PREF_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS artist_prefs (
        user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        artist_id  TEXT NOT NULL,
        mode       TEXT NOT NULL CHECK (mode IN ('more', 'mute')),
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (user_id, artist_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_artist_prefs_user ON artist_prefs(user_id, mode)",
)

_ARTIST_PREF_TABLES = "".join(
    statement.strip() + ";\n" for statement in _ARTIST_PREF_STATEMENTS
)

SCHEMA = (
    SCHEMA
    + "\n"
    + _SOURCE_STREAM_TABLES
    + _LISTEN_TABLES
    + _RECOMMEND_TABLES
    + _ARTIST_PREF_TABLES
)

# Жанры артиста для волны: листья и зонтики справочника Demer. Это кэш, а не
# данные пользователя, поэтому без внешнего ключа на `artists`: жанры нужны и
# для кандидатов, которых в каталоге ещё нет. `source` — откуда пришли жанры
# (deezer | musicbrainz | tags | pending | none), по нему же выбирается TTL.
_GENRE_TABLE_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS artist_genres (
        artist_id  TEXT PRIMARY KEY,
        genres     TEXT NOT NULL,
        source     TEXT,
        fetched_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
)

_GENRE_TABLES = "".join(
    statement.strip() + ";\n" for statement in _GENRE_TABLE_STATEMENTS
)

SCHEMA = SCHEMA + "\n" + _GENRE_TABLES

# Идентичность трека: ключ «та же песня» и alias'ы удалённых дублей. Ключи
# заполняет `tracks.ensure_track` и бэкфилл миграции v12; alias'ы остаются после
# слияния, чтобы старые id из кэшей клиентов вели на канон, а не в ошибку 70.
_IDENTITY_TABLE_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS track_keys (
        track_id   TEXT PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
        artist_key TEXT NOT NULL,
        title_key  TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_track_keys_lookup ON track_keys(artist_key, title_key)",
    """
    CREATE TABLE IF NOT EXISTS track_aliases (
        alias_id TEXT PRIMARY KEY,
        track_id TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_track_aliases_track ON track_aliases(track_id)",
)

_IDENTITY_TABLES = "".join(
    statement.strip() + ";\n" for statement in _IDENTITY_TABLE_STATEMENTS
)

SCHEMA = SCHEMA + "\n" + _IDENTITY_TABLES

# Жанры и метаданные на уровне трека: сырьё источников (`track_sources`),
# нормализованные листья/зонтики с весом и источником (`track_genres`) и
# очередь фонового добора кандидатов пула (`track_enrich_queue`).
# Внешних ключей на `tracks` намеренно нет: как и `artist_genres`, строки могут
# появиться у кандидата до `persist_tracks`.
_TRACK_GENRE_TABLE_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS track_sources (
        track_id   TEXT NOT NULL,
        provider   TEXT NOT NULL,
        ref        TEXT,
        payload    TEXT NOT NULL,
        fetched_at TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (track_id, provider)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS track_genres (
        track_id   TEXT NOT NULL,
        kind       TEXT NOT NULL CHECK (kind IN ('leaf', 'umbrella')),
        name       TEXT NOT NULL,
        source     TEXT NOT NULL,
        weight     REAL NOT NULL,
        is_primary INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (track_id, kind, name, source)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_track_genres_name ON track_genres(kind, name)",
    """
    CREATE TABLE IF NOT EXISTS track_enrich_queue (
        track_id   TEXT PRIMARY KEY,
        title      TEXT,
        artist     TEXT,
        duration   INTEGER,
        priority   INTEGER NOT NULL DEFAULT 0,
        attempts   INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        last_error TEXT
    )
    """,
)

_TRACK_GENRE_TABLES = "".join(
    statement.strip() + ";\n" for statement in _TRACK_GENRE_TABLE_STATEMENTS
)

SCHEMA = SCHEMA + "\n" + _TRACK_GENRE_TABLES

# Постоянный дневной агрегат статистики прослушивания: одна строка на
# пользователя + день (МСК) + трек. Сырой `listens` живёт 30 дней, а здесь
# копятся неделя/месяц/год; старше 400 дней сворачивается в `stats_monthly`.
_STATS_TABLE_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS stats_daily (
        user_id  TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        day      TEXT NOT NULL,
        track_id TEXT NOT NULL,
        plays    INTEGER NOT NULL DEFAULT 0,
        seconds  INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, day, track_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_stats_daily_day ON stats_daily(day)",
    """
    CREATE TABLE IF NOT EXISTS stats_monthly (
        user_id  TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        month    TEXT NOT NULL,
        track_id TEXT NOT NULL,
        plays    INTEGER NOT NULL DEFAULT 0,
        seconds  INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, month, track_id)
    )
    """,
)

_STATS_TABLES = "".join(
    statement.strip() + ";\n" for statement in _STATS_TABLE_STATEMENTS
)

SCHEMA = SCHEMA + "\n" + _STATS_TABLES

# Подкасты: общий каталог шоу/выпусков и личные избранное/прогресс. Отдельно
# от музыки, чтобы выпуски не смешивались с `tracks`, лайками, волной и статистикой.
_PODCAST_TABLE_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS podcast_shows (
        id              TEXT PRIMARY KEY,
        apple_id        TEXT UNIQUE,
        title           TEXT NOT NULL,
        author          TEXT,
        description     TEXT,
        cover_url       TEXT,
        language        TEXT,
        genres          TEXT,
        feed_url        TEXT UNIQUE,
        feed_etag       TEXT,
        feed_modified   TEXT,
        feed_fetched_at TEXT,
        last_error      TEXT,
        rejected_lang   INTEGER NOT NULL DEFAULT 0,
        created_at      TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS podcast_episodes (
        id           TEXT PRIMARY KEY,
        show_id      TEXT NOT NULL REFERENCES podcast_shows(id) ON DELETE CASCADE,
        guid         TEXT,
        title        TEXT NOT NULL,
        description  TEXT,
        published_at   TEXT,
        duration       INTEGER,
        audio_url      TEXT NOT NULL,
        mime           TEXT,
        size           INTEGER,
        cover_url      TEXT,
        created_at     TEXT NOT NULL DEFAULT (datetime('now')),
        episode_number INTEGER,
        UNIQUE(show_id, guid)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_podcast_episodes_show "
    "ON podcast_episodes(show_id, published_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS podcast_favorites (
        user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        show_id    TEXT NOT NULL REFERENCES podcast_shows(id) ON DELETE CASCADE,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (user_id, show_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS podcast_progress (
        user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        episode_id  TEXT NOT NULL REFERENCES podcast_episodes(id) ON DELETE CASCADE,
        position_ms INTEGER NOT NULL DEFAULT 0,
        duration_ms INTEGER,
        updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (user_id, episode_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_podcast_progress_user "
    "ON podcast_progress(user_id, updated_at DESC)",
)

_PODCAST_TABLES = "".join(
    statement.strip() + ";\n" for statement in _PODCAST_TABLE_STATEMENTS
)

SCHEMA = SCHEMA + "\n" + _PODCAST_TABLES

SCHEMA_VERSION = 17

# Таблицы, которые получили `user_id` в миграции v3→v4.
_USER_ID_TABLES = ("plays", "playlists", "devices", "jobs", "peers")

# v4 добавил `user_id` через ALTER, а ALTER в SQLite не умеет NOT NULL без
# дефолта и ставит колонку в конец. Поэтому в v6 эти таблицы (и `peer_blobs`,
# куда `path` тоже приехал через ALTER) пересобираются в точную форму `SCHEMA`:
# `user_id` становится NOT NULL, а порядок колонок — как у свежей базы. Текст
# здесь обязан совпадать со `SCHEMA`; расхождение ловит test_migration_v6 — он
# сравнивает `PRAGMA table_info` свежей и мигрированной базы по всем таблицам.
# `{name}` — имя временной таблицы: копия делается в неё, потом DROP и RENAME.
_CANONICAL_TABLE_DDL: dict[str, tuple[str, tuple[str, ...]]] = {
    "plays": (
        """CREATE TABLE {name} (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            track_id   TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
            played_at  TEXT NOT NULL DEFAULT (datetime('now')),
            seconds    INTEGER,
            completed  INTEGER NOT NULL DEFAULT 0
        )""",
        ("id", "user_id", "track_id", "played_at", "seconds", "completed"),
    ),
    "playlists": (
        """CREATE TABLE {name} (
            id         TEXT PRIMARY KEY,
            user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name       TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )""",
        ("id", "user_id", "name", "created_at", "updated_at"),
    ),
    "devices": (
        """CREATE TABLE {name} (
            id          TEXT PRIMARY KEY,
            user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name        TEXT,
            last_seen   TEXT,
            free_bytes  INTEGER,
            policy      TEXT
        )""",
        ("id", "user_id", "name", "last_seen", "free_bytes", "policy"),
    ),
    "jobs": (
        """CREATE TABLE {name} (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind       TEXT NOT NULL,
            payload    TEXT NOT NULL,
            state      TEXT NOT NULL DEFAULT 'pending',
            attempts   INTEGER NOT NULL DEFAULT 0,
            lease_until TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )""",
        ("id", "user_id", "kind", "payload", "state", "attempts", "lease_until", "created_at", "updated_at"),
    ),
    "peers": (
        """CREATE TABLE {name} (
            id           TEXT PRIMARY KEY,
            user_id      TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name         TEXT,
            endpoint     TEXT,
            secret_hash  TEXT,
            share_scope  TEXT NOT NULL DEFAULT 'users',
            tunnel_url   TEXT,
            tunnel_port  INTEGER,
            last_seen    TEXT,
            created_at   TEXT NOT NULL DEFAULT (datetime('now'))
        )""",
        (
            "id",
            "user_id",
            "name",
            "endpoint",
            "secret_hash",
            "share_scope",
            "tunnel_url",
            "tunnel_port",
            "last_seen",
            "created_at",
        ),
    ),
    # `path` добавился в v4 через ALTER и встал последним. Строки здесь не
    # личные, но порядок колонок — это тоже схема: расхождение со свежей базой
    # ловится тестом и чинится той же пересборкой.
    "peer_blobs": (
        """CREATE TABLE {name} (
            peer_id  TEXT NOT NULL REFERENCES peers(id) ON DELETE CASCADE,
            hash     TEXT NOT NULL REFERENCES blobs(hash) ON DELETE CASCADE,
            path     TEXT,
            added_at TEXT NOT NULL DEFAULT (datetime('now')),
            last_seen TEXT,
            PRIMARY KEY (peer_id, hash)
        )""",
        ("peer_id", "hash", "path", "added_at", "last_seen"),
    ),
}

# Индексы пересобранных таблиц: `DROP TABLE` уносит их вместе с таблицей,
# поэтому после RENAME их надо создать заново — те же, что в `SCHEMA`.
_CANONICAL_TABLE_INDEXES = (
    ("plays", "CREATE INDEX IF NOT EXISTS idx_plays_user ON plays(user_id, played_at)"),
    ("jobs", "CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state)"),
    ("peer_blobs", "CREATE INDEX IF NOT EXISTS idx_peer_blobs_hash ON peer_blobs(hash)"),
)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        is not None
    )


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _add_column(conn: sqlite3.Connection, table: str, definition: str) -> None:
    """Добавляет колонку, если её ещё нет.

    Отсутствующую таблицу молча пропускаем: такие базы чинит не миграция, а
    `SCHEMA` при создании с нуля. Иначе одна кривая копия базы навсегда
    блокирует обновление.
    """
    if not _table_exists(conn, table):
        return
    name = definition.split(" ", 1)[0]
    if name in _columns(conn, table):
        return
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")


def _migration_owner_id(conn: sqlite3.Connection) -> str:
    """Кому привязать строки, у которых владельца ещё нет.

    В базе v3 пользователей не было вообще, поэтому здесь всегда либо пусто,
    либо уже готовый владелец (повторный прогон миграции). Роль, логин и пароль
    ему выставит bootstrap — у миграции нет доступа к `DMU_USER`.
    """
    for query in (
        "SELECT id FROM users WHERE role = 'owner' ORDER BY created_at LIMIT 1",
        "SELECT id FROM users ORDER BY created_at LIMIT 1",
    ):
        row = conn.execute(query).fetchone()
        if row is not None:
            return row["id"]

    conn.execute(
        "INSERT INTO users(id, username, display_name, role) VALUES('u_owner', 'owner', 'owner', 'owner')"
    )
    return "u_owner"


def _rebuild_likes(conn: sqlite3.Connection, owner_id: str) -> None:
    """Лайк становится парой (пользователь, трек): одна таблица — пересборка.

    В SQLite нельзя сменить первичный ключ через `ALTER`, а `DROP TABLE` с
    включёнными внешними ключами безопасен только потому, что на `likes` никто
    не ссылается. Копия делается до удаления: потерять чужие лайки недопустимо.
    """
    if not _table_exists(conn, "likes"):
        conn.execute(
            "CREATE TABLE likes (user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
            "track_id TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE, "
            "created_at TEXT NOT NULL DEFAULT (datetime('now')), "
            "PRIMARY KEY (user_id, track_id))"
        )
        return
    columns = _columns(conn, "likes")
    if "user_id" in columns:
        return

    conn.execute(
        "CREATE TABLE likes_v4 ("
        "user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
        "track_id TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE, "
        "created_at TEXT NOT NULL DEFAULT (datetime('now')), "
        "PRIMARY KEY (user_id, track_id))"
    )
    # created_at был не всегда: без него подставляем текущее время, а не теряем лайк.
    created = "created_at" if "created_at" in columns else "datetime('now')"
    conn.execute(
        f"INSERT INTO likes_v4(user_id, track_id, created_at) "
        f"SELECT ?, track_id, {created} FROM likes",
        (owner_id,),
    )
    conn.execute("DROP TABLE likes")
    conn.execute("ALTER TABLE likes_v4 RENAME TO likes")


def _rebuild_playlist_items(conn: sqlite3.Connection) -> None:
    """Позиция в плейлисте уникальна: PRIMARY KEY(playlist_id, position).

    Дубли позиций, если они были, схлопываем: без этого `INSERT` в новую таблицу
    упадёт на конфликте и миграция не доедет до конца.
    """
    if not _table_exists(conn, "playlist_items"):
        conn.execute(
            "CREATE TABLE playlist_items ("
            "playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE, "
            "track_id TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE, "
            "position INTEGER NOT NULL, PRIMARY KEY (playlist_id, position))"
        )
        return
    if any(row[5] for row in conn.execute("PRAGMA table_info(playlist_items)")):
        # pk-флаг (шестая колонка table_info) уже стоит — пересобирать нечего.
        return

    conn.execute(
        "CREATE TABLE playlist_items_v4 ("
        "playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE, "
        "track_id TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE, "
        "position INTEGER NOT NULL, PRIMARY KEY (playlist_id, position))"
    )
    columns = _columns(conn, "playlist_items")
    track = "track_id" if "track_id" in columns else "NULL"
    conn.execute(
        "INSERT INTO playlist_items_v4(playlist_id, track_id, position) "
        f"SELECT playlist_id, {track}, position FROM playlist_items "
        "WHERE rowid IN (SELECT MIN(rowid) FROM playlist_items GROUP BY playlist_id, position)"
    )
    conn.execute("DROP TABLE playlist_items")
    conn.execute("ALTER TABLE playlist_items_v4 RENAME TO playlist_items")


def _migrate_v4(conn: sqlite3.Connection) -> None:
    """v3 → v4: пользователи, владельцы у личных данных, поля для туннеля пиров."""
    conn.execute("SAVEPOINT migrate_v4")
    try:
        for statement in _USER_TABLE_STATEMENTS:
            conn.execute(statement)

        owner_id = _migration_owner_id(conn)

        for table in _USER_ID_TABLES:
            _add_column(conn, table, "user_id TEXT REFERENCES users(id) ON DELETE CASCADE")

        # Дефолт `users`, а не `all`: раздача между людьми включена сразу
        # (decisions.md), но наружу библиотека не открывается.
        _add_column(conn, "peers", "share_scope TEXT NOT NULL DEFAULT 'users'")
        _add_column(conn, "peers", "tunnel_url TEXT")
        _add_column(conn, "peers", "tunnel_port INTEGER")
        _add_column(conn, "peer_blobs", "path TEXT")

        _rebuild_likes(conn, owner_id)
        _rebuild_playlist_items(conn)

        for table in _USER_ID_TABLES:
            if _table_exists(conn, table):
                conn.execute(
                    f"UPDATE {table} SET user_id = ? WHERE user_id IS NULL", (owner_id,)
                )

        conn.execute("CREATE INDEX IF NOT EXISTS idx_likes_track ON likes(track_id)")
        if _table_exists(conn, "plays"):
            conn.execute("CREATE INDEX IF NOT EXISTS idx_plays_user ON plays(user_id, played_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)")

        # Внешние ключи проверяем после пересборки: битая ссылка здесь означает
        # ошибку миграции, а не «данные такие». Пусть лучше не поднимется.
        broken = conn.execute("PRAGMA foreign_key_check").fetchall()
        if broken:
            tables = sorted({row[0] for row in broken})
            raise RuntimeError(
                f"миграция v4 оставила битые внешние ключи в таблицах {tables}: "
                "восстанови базу из бэкапа и разберись до повторного запуска"
            )

        conn.execute("RELEASE migrate_v4")
    except Exception:
        conn.execute("ROLLBACK TO migrate_v4")
        conn.execute("RELEASE migrate_v4")
        raise


def _restore_indexes(conn: sqlite3.Connection) -> None:
    """Индексы пересобранных таблиц: `DROP TABLE` уносит их вместе с таблицей."""
    for table, statement in _CANONICAL_TABLE_INDEXES:
        if _table_exists(conn, table):
            conn.execute(statement)


def _needs_rebuild(conn: sqlite3.Connection, table: str) -> bool:
    """Совпадает ли таблица с канонической формой `SCHEMA`.

    Сравниваем порядок и имена колонок: он и есть след `ALTER` из v4. Отдельно
    проверяем NOT NULL на `user_id` — порядок мог совпасть у базы, которую
    собирали руками, а ограничения в ней нет. Если таблицы нет, её чинит не
    миграция, а `SCHEMA` при создании с нуля.
    """
    if not _table_exists(conn, table):
        return False
    _, columns = _CANONICAL_TABLE_DDL[table]
    info = list(conn.execute(f"PRAGMA table_info({table})"))
    if [row[1] for row in info] != list(columns):
        return True
    return any(row[1] == "user_id" and not row[3] for row in info)


def _rebuild_to_canonical(conn: sqlite3.Connection, table: str, owner_id: str) -> None:
    """Пересобирает таблицу в форму `SCHEMA`: копия → DROP → RENAME."""
    ddl, columns = _CANONICAL_TABLE_DDL[table]
    existing = _columns(conn, table)
    missing = [name for name in columns if name not in existing]
    if missing:
        raise RuntimeError(
            f"таблица {table} без колонок {missing}: база не той версии, "
            "миграция v6 ждёт результат v2–v4"
        )

    temp = f"{table}_v6"
    conn.execute(ddl.format(name=temp))
    # `user_id` мог остаться NULL после ручной правки: привязываем к владельцу,
    # как это сделала v4, а не падаем на NOT NULL. В `peer_blobs` его нет вовсе.
    has_owner = "user_id" in columns
    values = ", ".join(
        "COALESCE(user_id, ?)" if name == "user_id" else name for name in columns
    )
    conn.execute(
        f"INSERT INTO {temp}({', '.join(columns)}) SELECT {values} FROM {table}",
        (owner_id,) if has_owner else (),
    )
    conn.execute(f"DROP TABLE {table}")
    conn.execute(f"ALTER TABLE {temp} RENAME TO {table}")


def _migrate_v6(conn: sqlite3.Connection) -> None:
    """v5 → v6: `user_id` в личных таблицах становится NOT NULL.

    `ALTER TABLE` в SQLite не умеет добавлять NOT NULL без дефолта, а дефолт для
    `user_id` — это враньё: «чужое по умолчанию». Значит, пересборка: копия,
    DROP, RENAME — и схема снова совпадает со свежей базой, вплоть до порядка
    колонок.

    Внешние ключи на время пересборки выключены, и это не небрежность.
    `peer_blobs` и `rtc_signals` ссылаются на `peers` с ON DELETE CASCADE, а
    `DROP TABLE peers` при включённых ключах делает неявный DELETE FROM и
    заодно уносит все расшаренные файлы и сигналы. `PRAGMA defer_foreign_keys`
    здесь не помогает — каскад срабатывает сразу (проверено). Поэтому:
    commit (внутри транзакции `PRAGMA foreign_keys` молча ничего не делает) →
    OFF → SAVEPOINT → пересборка → `foreign_key_check` → RELEASE → ON.
    """
    pending = [
        table for table in _CANONICAL_TABLE_DDL if _needs_rebuild(conn, table)
    ]
    if not pending:
        # Повтор после откатанного `user_version` или уже свежая база.
        _restore_indexes(conn)
        return

    if conn.in_transaction:
        # Иначе PRAGMA ниже — no-op, и `DROP TABLE peers` утащит чужие строки.
        conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    if conn.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise RuntimeError(
            "не удалось выключить внешние ключи для миграции v6: "
            "пересборка peers унесла бы расшаренные файлы"
        )

    try:
        conn.execute("SAVEPOINT migrate_v6")
        try:
            owner_id = _migration_owner_id(conn)
            for table in pending:
                _rebuild_to_canonical(conn, table, owner_id)
            _restore_indexes(conn)

            # Проверяем только пересобранные таблицы: остальные уже проверены
            # своими миграциями, а чужая битая ссылка не наше дело.
            broken = [
                row
                for row in conn.execute("PRAGMA foreign_key_check")
                if row[0] in pending
            ]
            if broken:
                tables = sorted({row[0] for row in broken})
                raise RuntimeError(
                    f"миграция v6 оставила битые внешние ключи в таблицах {tables}: "
                    "восстанови базу из бэкапа и разберись до повторного запуска"
                )

            conn.execute("RELEASE migrate_v6")
            conn.commit()
        except Exception:
            conn.execute("ROLLBACK TO migrate_v6")
            conn.execute("RELEASE migrate_v6")
            # Откат целиком: пока транзакция жива, PRAGMA foreign_keys — no-op.
            conn.rollback()
            raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


# --- v12: дедупликация треков ------------------------------------------------


def _db_file_path(conn: sqlite3.Connection) -> Path | None:
    """Файл основной базы; у in-memory базы пути нет."""
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main":
            raw = row[2]
            return Path(raw) if raw else None
    return None


def backup_before_v12(conn: sqlite3.Connection) -> Path | None:
    """Копия базы до глобального слияния дублей: `dmu.db.pre-v12-<время>`.

    Миграция удаляет строки у всех пользователей, поэтому без копии откатить
    её нечем. Повторный запуск (после откатанного `user_version`) вторую копию
    не плодит: годится уже лежащая рядом. Свежие базы сюда не попадают — их
    создаёт `init_db` сразу по SCHEMA.
    """
    path = _db_file_path(conn)
    if path is None or not path.exists():
        return None
    if any(path.parent.glob(f"{path.name}.pre-v12-*")):
        return None
    if conn.in_transaction:
        conn.commit()
    target = path.parent / f"{path.name}.pre-v12-{time.strftime('%Y%m%d-%H%M%S')}"
    serial = 1
    while target.exists():
        target = path.parent / f"{path.name}.pre-v12-{time.strftime('%Y%m%d-%H%M%S')}-{serial}"
        serial += 1

    checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if checkpoint is not None and checkpoint[0]:
        # Кто-то держит базу: снимаем консистентную копию средствами SQLite.
        dest = sqlite3.connect(target)
        try:
            conn.backup(dest)
        finally:
            dest.close()
    else:
        shutil.copy2(path, target)
    return target


_TRACK_MERGE_FIELDS = (
    "album_id",
    "artist_id",
    "track_no",
    "disc_no",
    "year",
    "duration",
    "size",
    "suffix",
    "content_type",
    "bitrate",
)


def _track_artist_names(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute(
        "SELECT t.id AS id, COALESCE(ar.name, '') AS artist_name "
        "FROM tracks t LEFT JOIN artists ar ON ar.id = t.artist_id"
    )
    return {row["id"]: row["artist_name"] for row in rows}


def _table_counts(conn: sqlite3.Connection, table: str) -> dict[str, int]:
    rows = conn.execute(f"SELECT track_id, COUNT(*) AS n FROM {table} GROUP BY track_id")
    return {row["track_id"]: int(row["n"]) for row in rows}


def _load_jobs(conn: sqlite3.Connection) -> list[dict]:
    """Разобранные задания: payload правится в JSON, ссылка на трек — внутри."""
    jobs: list[dict] = []
    for row in conn.execute("SELECT id, user_id, kind, state, payload FROM jobs ORDER BY id"):
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            payload = None
        track = payload.get("track_id") if isinstance(payload, dict) else None
        jobs.append(
            {
                "id": row["id"],
                "user_id": row["user_id"],
                "kind": row["kind"],
                "state": row["state"],
                "payload": payload,
                "track_id": track,
            }
        )
    return jobs


def _cluster_tracks(tracks: list[dict], artist_names: dict[str, str]) -> list[list[dict]]:
    """Группы дублей: одинаковый ключ + связность по окну длительности."""
    by_key: dict[tuple[str, str], list[dict]] = {}
    for track in tracks:
        key = matching.track_key(artist_names.get(track["id"], ""), track["title"])
        if not key[0] or not key[1]:
            continue
        by_key.setdefault(key, []).append(track)

    clusters: list[list[dict]] = []
    for group in by_key.values():
        if len(group) < 2:
            continue
        parent = {track["id"]: track["id"] for track in group}

        def find(item: str) -> str:
            while parent[item] != item:
                parent[item] = parent[parent[item]]
                item = parent[item]
            return item

        def union(left: str, right: str) -> None:
            root_left, root_right = find(left), find(right)
            if root_left != root_right:
                parent[root_right] = root_left

        for index, left in enumerate(group):
            for right in group[index + 1 :]:
                if matching.duration_match(left.get("duration"), right.get("duration")):
                    union(left["id"], right["id"])
        buckets: dict[str, list[dict]] = {}
        for track in group:
            buckets.setdefault(find(track["id"]), []).append(track)
        clusters.extend(bucket for bucket in buckets.values() if len(bucket) > 1)
    return clusters


def _merge_reactions(
    conn: sqlite3.Connection, cluster_ids: list[str], canonical_id: str
) -> None:
    """Лайки и дизлайки — тринарное состояние: побеждает более позднее действие.

    При равенстве времени дизлайк сильнее: «не играть» безопаснее случайного
    лайка. После слияния у пользователя остаётся не больше одной строки на канон.
    """
    marks = ",".join("?" for _ in cluster_ids)
    chosen: dict[str, tuple[tuple[str, int], str, str]] = {}
    for table, kind, priority in (("likes", "like", 0), ("dislikes", "dislike", 1)):
        for row in conn.execute(
            f"SELECT user_id, created_at FROM {table} WHERE track_id IN ({marks})",
            cluster_ids,
        ):
            stamp = str(row["created_at"] or "")
            rank = (stamp, priority)
            current = chosen.get(row["user_id"])
            if current is None or rank > current[0]:
                chosen[row["user_id"]] = (rank, kind, stamp)

    for table in ("likes", "dislikes"):
        conn.execute(f"DELETE FROM {table} WHERE track_id IN ({marks})", cluster_ids)
    for user_id, (_, kind, stamp) in chosen.items():
        table = "likes" if kind == "like" else "dislikes"
        conn.execute(
            f"INSERT INTO {table}(user_id, track_id, created_at) VALUES(?, ?, ?)",
            (user_id, canonical_id, stamp),
        )


def _merge_playlists(conn: sqlite3.Connection, cluster_ids: set[str], canonical_id: str) -> None:
    marks = ",".join("?" for _ in cluster_ids)
    playlist_ids = [
        row["playlist_id"]
        for row in conn.execute(
            f"SELECT DISTINCT playlist_id FROM playlist_items WHERE track_id IN ({marks})",
            list(cluster_ids),
        )
    ]
    for playlist_id in playlist_ids:
        rows = conn.execute(
            "SELECT track_id, position FROM playlist_items "
            "WHERE playlist_id = ? ORDER BY position, rowid",
            (playlist_id,),
        ).fetchall()
        if not rows:
            continue
        start = min(int(row["position"]) for row in rows)
        kept: list[str] = []
        seen_cluster = False
        for row in rows:
            track_id = row["track_id"]
            if track_id in cluster_ids:
                if seen_cluster:
                    # Вторая копия той же песни в плейлисте — лишняя.
                    continue
                seen_cluster = True
                track_id = canonical_id
            kept.append(track_id)
        conn.execute("DELETE FROM playlist_items WHERE playlist_id = ?", (playlist_id,))
        for offset, track_id in enumerate(kept):
            conn.execute(
                "INSERT INTO playlist_items(playlist_id, track_id, position) VALUES(?, ?, ?)",
                (playlist_id, track_id, start + offset),
            )


def _merge_jobs(
    conn: sqlite3.Connection,
    jobs: list[dict],
    cluster_ids: set[str],
    canonical_id: str,
    *,
    canonical_has_file: bool,
) -> None:
    """Переписывает track_id в payload; лишние задания клонов убирает."""
    pending_downloads: list[dict] = []
    for job in jobs:
        track_id = job["track_id"]
        if track_id not in cluster_ids:
            continue
        payload = job["payload"]
        if isinstance(payload, dict):
            payload = dict(payload)
            payload["track_id"] = canonical_id
            conn.execute(
                "UPDATE jobs SET payload = ? WHERE id = ?",
                (json.dumps(payload, ensure_ascii=False), job["id"]),
            )
        if job["kind"] == "download" and job["state"] in ("pending", "running"):
            pending_downloads.append(job)

    survivors: list[dict] = []
    for job in pending_downloads:
        clone = job["track_id"] != canonical_id
        if canonical_has_file and clone:
            conn.execute("DELETE FROM jobs WHERE id = ?", (job["id"],))
            continue
        survivors.append(job)

    # Несколько лайков на один канон не должны ставить несколько одинаковых
    # заданий: у пользователя остаётся самое раннее из ещё не выполненных.
    seen: set[str] = set()
    for job in survivors:
        if job["user_id"] in seen:
            conn.execute("DELETE FROM jobs WHERE id = ?", (job["id"],))
            continue
        seen.add(job["user_id"])


def _merge_sources(conn: sqlite3.Connection, dups: list[str], canonical_id: str) -> None:
    marks = ",".join("?" for _ in dups)
    for row in conn.execute(
        f"SELECT id, provider, ref FROM sources WHERE track_id IN ({marks})", dups
    ).fetchall():
        twin = conn.execute(
            "SELECT 1 FROM sources WHERE track_id = ? AND provider = ? AND ref = ?",
            (canonical_id, row["provider"], row["ref"]),
        ).fetchone()
        if twin is not None:
            conn.execute("DELETE FROM sources WHERE id = ?", (row["id"],))
        else:
            conn.execute(
                "UPDATE sources SET track_id = ? WHERE id = ?", (canonical_id, row["id"])
            )


def _merge_streams(conn: sqlite3.Connection, dups: list[str], canonical_id: str) -> None:
    marks = ",".join("?" for _ in dups)
    for row in conn.execute(
        f"SELECT track_id, provider, last_ok_at, expires_at FROM source_streams "
        f"WHERE track_id IN ({marks})",
        dups,
    ).fetchall():
        existing = conn.execute(
            "SELECT rowid, last_ok_at, expires_at FROM source_streams "
            "WHERE track_id = ? AND provider = ?",
            (canonical_id, row["provider"]),
        ).fetchone()
        if existing is None:
            conn.execute(
                "UPDATE source_streams SET track_id = ? WHERE track_id = ? AND provider = ?",
                (canonical_id, row["track_id"], row["provider"]),
            )
            continue
        fresh_dup = (str(row["last_ok_at"] or ""), str(row["expires_at"] or ""))
        fresh_canonical = (
            str(existing["last_ok_at"] or ""),
            str(existing["expires_at"] or ""),
        )
        if fresh_dup > fresh_canonical:
            conn.execute(
                "DELETE FROM source_streams WHERE track_id = ? AND provider = ?",
                (canonical_id, row["provider"]),
            )
            conn.execute(
                "UPDATE source_streams SET track_id = ? WHERE track_id = ? AND provider = ?",
                (canonical_id, row["track_id"], row["provider"]),
            )
        else:
            conn.execute(
                "DELETE FROM source_streams WHERE track_id = ? AND provider = ?",
                (row["track_id"], row["provider"]),
            )


def _merge_blobs(conn: sqlite3.Connection, dups: list[str], canonical_id: str) -> None:
    marks = ",".join("?" for _ in dups)
    for row in conn.execute(
        f"SELECT track_id, hash, is_verified FROM track_blobs WHERE track_id IN ({marks})",
        dups,
    ).fetchall():
        conn.execute(
            "INSERT INTO track_blobs(track_id, hash, is_verified) VALUES(?, ?, ?) "
            "ON CONFLICT(track_id, hash) DO UPDATE SET "
            "is_verified = MAX(track_blobs.is_verified, excluded.is_verified)",
            (canonical_id, row["hash"], row["is_verified"]),
        )
    conn.execute(f"DELETE FROM track_blobs WHERE track_id IN ({marks})", dups)


def _merge_track_meta(
    conn: sqlite3.Connection, dups: list[str], canonical_id: str
) -> None:
    """Переносит per-track метаданные и жанры с дублей на канон.

    Таблицы v13 могут ещё не существовать, когда `_merge_cluster` вызывает эту
    функцию из миграции v12 на старой базе: тогда просто пропускаем шаг.
    """
    marks = ",".join("?" for _ in dups)
    if _table_exists(conn, "track_sources"):
        for row in conn.execute(
            f"SELECT track_id, provider, ref, payload, fetched_at FROM track_sources "
            f"WHERE track_id IN ({marks})",
            dups,
        ).fetchall():
            existing = conn.execute(
                "SELECT fetched_at FROM track_sources WHERE track_id = ? AND provider = ?",
                (canonical_id, row["provider"]),
            ).fetchone()
            if existing is None or str(row["fetched_at"] or "") > str(existing["fetched_at"] or ""):
                conn.execute(
                    "INSERT INTO track_sources(track_id, provider, ref, payload, fetched_at) "
                    "VALUES(?, ?, ?, ?, ?) ON CONFLICT(track_id, provider) DO UPDATE SET "
                    "ref = excluded.ref, payload = excluded.payload, "
                    "fetched_at = excluded.fetched_at",
                    (canonical_id, row["provider"], row["ref"], row["payload"], row["fetched_at"]),
                )
        conn.execute(f"DELETE FROM track_sources WHERE track_id IN ({marks})", dups)

    if _table_exists(conn, "track_genres"):
        for row in conn.execute(
            f"SELECT track_id, kind, name, source, weight, is_primary, updated_at "
            f"FROM track_genres WHERE track_id IN ({marks})",
            dups,
        ).fetchall():
            conn.execute(
                "INSERT INTO track_genres(track_id, kind, name, source, weight, "
                "is_primary, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(track_id, kind, name, source) DO UPDATE SET "
                "weight = MAX(track_genres.weight, excluded.weight), "
                "is_primary = MAX(track_genres.is_primary, excluded.is_primary), "
                "updated_at = MAX(track_genres.updated_at, excluded.updated_at)",
                (
                    canonical_id,
                    row["kind"],
                    row["name"],
                    row["source"],
                    row["weight"],
                    row["is_primary"],
                    row["updated_at"],
                ),
            )
        conn.execute(f"DELETE FROM track_genres WHERE track_id IN ({marks})", dups)

    if _table_exists(conn, "track_enrich_queue"):
        for row in conn.execute(
            f"SELECT track_id, title, artist, duration, priority, attempts, created_at, "
            f"last_error FROM track_enrich_queue WHERE track_id IN ({marks})",
            dups,
        ).fetchall():
            existing = conn.execute(
                "SELECT track_id FROM track_enrich_queue WHERE track_id = ?",
                (canonical_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "UPDATE track_enrich_queue SET track_id = ? WHERE track_id = ?",
                    (canonical_id, row["track_id"]),
                )
            else:
                conn.execute(
                    "UPDATE track_enrich_queue SET priority = MAX(priority, ?) "
                    "WHERE track_id = ?",
                    (row["priority"], canonical_id),
                )
        conn.execute(f"DELETE FROM track_enrich_queue WHERE track_id IN ({marks})", dups)


def _fill_canonical_metadata(
    conn: sqlite3.Connection, canonical: dict, dups: list[dict]
) -> None:
    """Канон был беднее на поля — добираем их с дублей, свои значения не трогаем."""
    updates: dict[str, object] = {}
    for field in _TRACK_MERGE_FIELDS:
        if canonical.get(field) not in (None, 0, ""):
            continue
        for dup in dups:
            value = dup.get(field)
            if value not in (None, 0, ""):
                updates[field] = value
                break
    if not canonical.get("is_uncensored") and any(dup.get("is_uncensored") for dup in dups):
        updates["is_uncensored"] = 1
    if not updates:
        return
    assignments = ", ".join(f"{field} = ?" for field in updates)
    conn.execute(
        f"UPDATE tracks SET {assignments} WHERE id = ?",
        (*updates.values(), canonical["id"]),
    )


def _merge_cluster(
    conn: sqlite3.Connection,
    cluster: list[dict],
    links: dict[str, int],
    files: dict[str, bool],
    jobs: list[dict],
) -> None:
    metas = [
        {
            "track_id": track["id"],
            "links": links.get(track["id"], 0),
            "has_file": files.get(track["id"], False),
            "created_at": track["created_at"],
        }
        for track in cluster
    ]
    canonical_meta = matching.pick_canonical(metas)
    assert canonical_meta is not None
    canonical_id = str(canonical_meta["track_id"])
    canonical = next(track for track in cluster if track["id"] == canonical_id)
    dups_rows = [track for track in cluster if track["id"] != canonical_id]
    dups = [str(track["id"]) for track in dups_rows]
    cluster_ids = {str(track["id"]) for track in cluster}
    cluster_list = sorted(cluster_ids)

    _merge_reactions(conn, cluster_list, canonical_id)

    marks = ",".join("?" for _ in dups)
    conn.execute(f"UPDATE plays SET track_id = ? WHERE track_id IN ({marks})", (canonical_id, *dups))
    conn.execute(f"UPDATE listens SET track_id = ? WHERE track_id IN ({marks})", (canonical_id, *dups))
    _merge_playlists(conn, cluster_ids, canonical_id)
    _merge_sources(conn, dups, canonical_id)
    _merge_streams(conn, dups, canonical_id)
    if _table_exists(conn, "track_blobs"):
        _merge_blobs(conn, dups, canonical_id)
    _merge_track_meta(conn, dups, canonical_id)
    if _table_exists(conn, "jobs"):
        _merge_jobs(
            conn,
            jobs,
            cluster_ids,
            canonical_id,
            canonical_has_file=bool(files.get(canonical_id, False)),
        )

    _fill_canonical_metadata(conn, canonical, dups_rows)
    for dup_id in dups:
        conn.execute(
            "INSERT INTO track_aliases(alias_id, track_id) VALUES(?, ?) "
            "ON CONFLICT(alias_id) DO UPDATE SET track_id = excluded.track_id",
            (dup_id, canonical_id),
        )
    conn.execute(
        f"UPDATE track_aliases SET track_id = ? WHERE track_id IN ({marks})",
        (canonical_id, *dups),
    )
    conn.execute(f"DELETE FROM track_keys WHERE track_id IN ({marks})", dups)
    conn.execute(f"DELETE FROM tracks WHERE id IN ({marks})", dups)


def _rebuild_track_keys(conn: sqlite3.Connection) -> None:
    """Ключи для всех оставшихся треков; осиротевшие строки убираются."""
    conn.execute("DELETE FROM track_keys WHERE track_id NOT IN (SELECT id FROM tracks)")
    artist_names = _track_artist_names(conn)
    rows = conn.execute("SELECT id, title FROM tracks").fetchall()
    for row in rows:
        artist_key, title_key = matching.track_key(
            artist_names.get(row["id"], ""), row["title"]
        )
        conn.execute(
            "INSERT INTO track_keys(track_id, artist_key, title_key) VALUES(?, ?, ?) "
            "ON CONFLICT(track_id) DO UPDATE SET artist_key = excluded.artist_key, "
            "title_key = excluded.title_key",
            (row["id"], artist_key, title_key),
        )


def _merge_duplicate_tracks(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 0:
        # Пустая база (в том числе синтетическая старая схема с одной колонкой):
        # таблицы созданы, дублей нет, ключи заполнять нечего.
        return
    tracks = [
        dict(row)
        for row in conn.execute(
            "SELECT id, album_id, artist_id, title, track_no, disc_no, year, duration, "
            "size, suffix, content_type, bitrate, path, is_uncensored, created_at "
            "FROM tracks ORDER BY id"
        )
    ]
    artist_names = _track_artist_names(conn)

    links: dict[str, int] = {track["id"]: 0 for track in tracks}
    for table in (
        "likes",
        "dislikes",
        "plays",
        "listens",
        "playlist_items",
        "sources",
        "source_streams",
        "track_blobs",
        "track_sources",
        "track_genres",
    ):
        # Таблиц v13 нет, когда v12 едет по старой базе; legacy-таблицы v14
        # могли быть уже удалены при повторном прогоне по свежей схеме.
        if not _table_exists(conn, table):
            continue
        for track_id, count in _table_counts(conn, table).items():
            if track_id in links:
                links[track_id] += count
    jobs = _load_jobs(conn) if _table_exists(conn, "jobs") else []
    for job in jobs:
        track_id = job["track_id"]
        if isinstance(track_id, str) and track_id in links:
            links[track_id] += 1

    blob_counts = _table_counts(conn, "track_blobs") if _table_exists(conn, "track_blobs") else {}
    files = {
        track["id"]: bool(
            blob_counts.get(track["id"])
            or track.get("size")
            or track.get("suffix")
            or track.get("content_type")
        )
        for track in tracks
    }

    clusters = _cluster_tracks(tracks, artist_names)
    for cluster in clusters:
        _merge_cluster(conn, cluster, links, files, jobs)

    conn.execute("DELETE FROM track_aliases WHERE track_id NOT IN (SELECT id FROM tracks)")
    _rebuild_track_keys(conn)


def _migrate_v12(conn: sqlite3.Connection) -> None:
    """Глобальное слияние дублей треков + ключи идентичности и alias'ы.

    Всё под одним SAVEPOINT: ошибка откатывает и данные, и новые таблицы.
    Копия базы снимается до первого изменения.
    """
    backup_before_v12(conn)
    conn.execute("SAVEPOINT migrate_v12")
    try:
        for statement in _IDENTITY_TABLE_STATEMENTS:
            conn.execute(statement)
        _merge_duplicate_tracks(conn)
        broken = conn.execute("PRAGMA foreign_key_check").fetchall()
        if broken:
            tables = sorted({row[0] for row in broken})
            raise RuntimeError(
                f"миграция v12 оставила битые внешние ключи в таблицах {tables}: "
                "восстанови базу из бэкапа dmu.db.pre-v12-* и разберись до повторного запуска"
            )
        conn.execute("RELEASE migrate_v12")
        conn.commit()
    except Exception:
        conn.execute("ROLLBACK TO migrate_v12")
        conn.execute("RELEASE migrate_v12")
        conn.rollback()
        raise


# Миграции для уже существующих баз. Свежая база создаётся сразу по SCHEMA.
# Шаг — либо готовый SQL, либо функция: пересборку таблицы строкой не выразить.
MigrationStep = str | Callable[[sqlite3.Connection], None]

MIGRATIONS: dict[int, list[MigrationStep]] = {
    2: [
        "ALTER TABLE peers ADD COLUMN secret_hash TEXT",
        "ALTER TABLE peer_blobs ADD COLUMN last_seen TEXT",
        "ALTER TABLE jobs ADD COLUMN lease_until TEXT",
        "ALTER TABLE track_blobs ADD COLUMN is_verified INTEGER NOT NULL DEFAULT 0",
    ],
    3: [
        """
        CREATE TABLE IF NOT EXISTS rtc_signals (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id   TEXT NOT NULL,
            from_peer    TEXT NOT NULL REFERENCES peers(id) ON DELETE CASCADE,
            to_peer      TEXT NOT NULL REFERENCES peers(id) ON DELETE CASCADE,
            kind         TEXT NOT NULL,
            payload      TEXT NOT NULL,
            created_at   TEXT NOT NULL DEFAULT (datetime('now')),
            delivered_at TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_rtc_inbox ON rtc_signals(to_peer, delivered_at, id)",
        "CREATE INDEX IF NOT EXISTS idx_rtc_created ON rtc_signals(created_at)",
    ],
    4: [_migrate_v4],
    # v4 → v5: инвайты. Шаги идемпотентны (`IF NOT EXISTS`), поэтому повтор
    # после откатанного `user_version` ничего не ломает.
    5: list(_INVITE_TABLE_STATEMENTS),
    # v5 → v6: `user_id` становится NOT NULL — пересборкой пяти таблиц.
    6: [_migrate_v6],
    # v6 → v7: кэш прямых ссылок. Шаг идемпотентен (`IF NOT EXISTS`), поэтому
    # повтор после откатанного `user_version` ничего не ломает: кэш не данные.
    7: list(_SOURCE_STREAM_STATEMENTS),
    # v7 → v8: журнал прослушиваний для дашборда. Шаги идемпотентны, данные
    # `plays` не трогаются: у волны свой срок жизни и своя таблица.
    8: list(_LISTEN_STATEMENTS),
    # v8 → v9: таблицы рекомендаций. Только создание таблиц, ничего не
    # переписывается: старые данные волне нужны как есть.
    9: list(_RECOMMEND_TABLE_STATEMENTS),
    # v9 → v10: предпочтения по артисту («чаще» / «не играть») из меню трека.
    # Новая таблица, данные не трогаем.
    10: list(_ARTIST_PREF_STATEMENTS),
    # v10 → v11: кэш жанров артистов для жанровой волны. Только новая таблица,
    # идемпотентно, старые данные не трогаем.
    11: list(_GENRE_TABLE_STATEMENTS),
    # v11 → v12: идентичность трека — таблицы ключей и alias'ов плюс глобальное
    # слияние дублей всех пользователей. Бэкап снимается внутри шага.
    12: [_migrate_v12],
    # v12 → v13: per-track метаданные источников и жанры + очередь фонового
    # обогащения. Только новые таблицы, данные не трогаем.
    13: list(_TRACK_GENRE_TABLE_STATEMENTS),
    # v13 → v14: P2P/WebRTC/ПК-воркер удалены из продукта. Таблицы сети и
    # очереди заданий больше не используются: удаляем их вместе с содержимым.
    # Лайки, история, плейлисты и жанры живут в других таблицах и не задеты.
    14: [
        "DROP TABLE IF EXISTS rtc_signals",
        "DROP TABLE IF EXISTS peer_blobs",
        "DROP TABLE IF EXISTS peers",
        "DROP TABLE IF EXISTS jobs",
        "DROP TABLE IF EXISTS track_blobs",
        "DROP TABLE IF EXISTS blobs",
    ],
    # v14 → v15: персональная статистика прослушивания. Создаём постоянные
    # агрегаты и best-effort заполняем историю из ещё живых listens/plays.
    # Шаг идемпотентен: флаг бэкфилла лежит в meta.
    15: list(_STATS_TABLE_STATEMENTS) + [lambda conn: _backfill_stats(conn)],
    # v15 → v16: подкасты — отдельные таблицы шоу, выпусков, избранного и прогресса.
    # Только новые таблицы/индексы, данные пользователей не трогаем.
    16: list(_PODCAST_TABLE_STATEMENTS),
    # v16 → v17: номер выпуска (`itunes:episode` / из заголовка) для списка шоу.
    # Только новая nullable-колонка, существующие выпуски и прогресс не трогаем.
    17: ["ALTER TABLE podcast_episodes ADD COLUMN episode_number INTEGER"],
}


def _backfill_stats(conn: sqlite3.Connection) -> None:
    """Миграционный шаг v15: делегирует бэкфилл модулю `stats` без цикла импорта."""
    from . import stats as stats_module

    stats_module.backfill(conn)


# Имя старого «Микса дня», который клиент умел материализовать в плейлист.
# Больше не используется: строки с этим точным именем подчищаются на старте.
LEGACY_MIX_PLAYLIST_NAME = "NaviCloud Mix"


def prune_legacy_mix_playlists(path: Path) -> int:
    """Удаляет материализованные когда-то «Миксы дня»; чужие плейлисты не трогает."""
    with connect(path) as conn:
        cursor = conn.execute(
            "DELETE FROM playlists WHERE name = ?", (LEGACY_MIX_PLAYLIST_NAME,)
        )
        return cursor.rowcount


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(path: Path) -> None:
    """Создаёт базу или доводит её до текущей версии схемы.

    Без этого первая же новая колонка на боевой базе падает в рантайме с `no such column`.
    """
    with connect(path) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]

        if version == 0 and not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'tracks'"
        ).fetchone():
            conn.executescript(SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        else:
            if version == 0:
                # База есть, но версия не проставлена: это схема v1.
                version = 1
            for target in range(version + 1, SCHEMA_VERSION + 1):
                for step in MIGRATIONS.get(target, []):
                    if callable(step):
                        step(conn)
                        continue
                    try:
                        conn.execute(step)
                    except sqlite3.OperationalError as exc:
                        if "duplicate column" not in str(exc).lower():
                            raise
                conn.execute(f"PRAGMA user_version = {target}")

        # Служебная таблица могла не пережить ручную правку или старую миграцию.
        conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(SCHEMA_VERSION),),
        )
