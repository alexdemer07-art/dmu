-- Схема v3 «как была»: ровно то состояние боевой базы до перехода на пользователей.
-- Нужна тесту миграции, чтобы проверить переход 3 -> 4 на настоящей форме данных,
-- а не на выдумке из двух колонок. Менять этот файл нельзя: он фиксирует прошлое.

CREATE TABLE artists (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    sort_name   TEXT,
    cover_art   TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE albums (
    id          TEXT PRIMARY KEY,
    artist_id   TEXT REFERENCES artists(id) ON DELETE SET NULL,
    name        TEXT NOT NULL,
    year        INTEGER,
    cover_art   TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE tracks (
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
    path          TEXT,
    is_uncensored INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_tracks_album  ON tracks(album_id);
CREATE INDEX idx_tracks_artist ON tracks(artist_id);

CREATE TABLE sources (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id   TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    provider   TEXT NOT NULL,
    ref        TEXT NOT NULL,
    quality    TEXT,
    picked_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE likes (
    track_id   TEXT PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE plays (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id   TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    played_at  TEXT NOT NULL DEFAULT (datetime('now')),
    seconds    INTEGER,
    completed  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE playlists (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE playlist_items (
    playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    track_id    TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL
);

CREATE TABLE devices (
    id          TEXT PRIMARY KEY,
    name        TEXT,
    last_seen   TEXT,
    free_bytes  INTEGER,
    policy      TEXT
);

CREATE TABLE jobs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,
    payload    TEXT NOT NULL,
    state      TEXT NOT NULL DEFAULT 'pending',
    attempts   INTEGER NOT NULL DEFAULT 0,
    lease_until TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_jobs_state ON jobs(state);

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE catalog_cache (
    key        TEXT PRIMARY KEY,
    payload    TEXT NOT NULL,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE blobs (
    hash       TEXT PRIMARY KEY,
    size       INTEGER,
    suffix     TEXT,
    duration   INTEGER,
    bitrate    INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE track_blobs (
    track_id    TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    hash        TEXT NOT NULL REFERENCES blobs(hash) ON DELETE CASCADE,
    is_verified INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (track_id, hash)
);

CREATE TABLE peers (
    id           TEXT PRIMARY KEY,
    name         TEXT,
    endpoint     TEXT,
    secret_hash  TEXT,
    last_seen    TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE peer_blobs (
    peer_id  TEXT NOT NULL REFERENCES peers(id) ON DELETE CASCADE,
    hash     TEXT NOT NULL REFERENCES blobs(hash) ON DELETE CASCADE,
    added_at TEXT NOT NULL DEFAULT (datetime('now')),
    last_seen TEXT,
    PRIMARY KEY (peer_id, hash)
);
CREATE INDEX idx_peer_blobs_hash ON peer_blobs(hash);

CREATE TABLE rtc_signals (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   TEXT NOT NULL,
    from_peer    TEXT NOT NULL REFERENCES peers(id) ON DELETE CASCADE,
    to_peer      TEXT NOT NULL REFERENCES peers(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,
    payload      TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    delivered_at TEXT
);
CREATE INDEX idx_rtc_inbox ON rtc_signals(to_peer, delivered_at, id);
CREATE INDEX idx_rtc_created ON rtc_signals(created_at);

PRAGMA user_version = 3;
