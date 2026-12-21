"""Миграция v11 → v12: глобальное слияние дублей треков, ключи и alias'ы.

Синтетическая база v11 с двумя (и третьим для ничьей) пользователями, дублями
внутри и вне окна длительности, конфликтами лайк/дизлайк по времени, плейлистом
с повторами, заданиями, источниками, блобами и прослушиваниями.

Проверяем результат глазами пользователя: одна песня — один канон, старые id
ведут на него через alias'ы, связи и история не потеряны, бэкап лежит рядом.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app import db
from app.db import SCHEMA_VERSION, connect, init_db

BLOB_A = "a" * 64
BLOB_B = "b" * 64


def build_v11(path: Path) -> Path:
    """База ровно в том виде, в каком её оставила v11, с дублями всех сортов."""
    init_db(path)
    with connect(path) as conn:
        # Убираем таблицы v12 и откатываем версию: получаем честную v11.
        conn.execute("DROP TABLE track_keys")
        conn.execute("DROP TABLE track_aliases")
        conn.execute("PRAGMA user_version = 11")
        # В v11 ещё были таблицы P2P/воркера: в схеме v14 их уже нет, поэтому
        # для честной фикстуры v11 создаём их здесь в старом виде.
        conn.executescript(
            '''
            CREATE TABLE blobs (
                hash TEXT PRIMARY KEY, size INTEGER, suffix TEXT, duration INTEGER,
                bitrate INTEGER, created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE track_blobs (
                track_id TEXT NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
                hash TEXT NOT NULL REFERENCES blobs(hash) ON DELETE CASCADE,
                is_verified INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (track_id, hash)
            );
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                kind TEXT NOT NULL, payload TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0, lease_until TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE INDEX idx_jobs_state ON jobs(state);
            '''
        )

        conn.executemany(
            "INSERT INTO users(id, username, display_name) VALUES(?, ?, ?)",
            [("u1", "user1", "Первый"), ("u2", "user2", "Второй"), ("u3", "user3", "Третий")],
        )
        conn.executemany(
            "INSERT INTO artists(id, name) VALUES(?, ?)",
            [
                ("ar_animal", "Animal ДжаZ"),
                ("ar_splin", "Сплин"),
                ("ar_kino", "Кино"),
            ],
        )
        conn.executemany(
            "INSERT INTO albums(id, artist_id, name, year) VALUES(?, ?, ?, ?)",
            [
                ("al_1", "ar_animal", "Альбом 1", 2005),
                ("al_2", "ar_animal", "Переиздание", 2010),
                ("al_3", "ar_splin", "Гранатовый альбом", 1998),
            ],
        )
        conn.executemany(
            "INSERT INTO tracks(id, album_id, artist_id, title, track_no, disc_no, year, "
            "duration, size, suffix, content_type, bitrate, is_uncensored, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                # Кластер A: одна песня в трёх изданиях, длительности 263 и 231.
                (
                    "tr_263", "al_1", "ar_animal", "Три полоски", 1, None, None,
                    263, None, None, None, None, 0, "2026-01-01 00:00:00",
                ),
                (
                    "tr_231", "al_2", "ar_animal", "Три полоски (Remastered)", None, None,
                    2010, 231, None, None, None, None, 1, "2026-02-01 00:00:00",
                ),
                (
                    "tr_live", "al_2", "ar_animal", "Три полоски (Live)", None, None,
                    None, 263, None, None, None, None, 0, "2026-03-01 00:00:00",
                ),
                # Та же песня, но длительность вне окна: отдельный трек.
                (
                    "tr_far", "al_1", "ar_animal", "Три полоски", None, None, None,
                    400, None, None, None, None, 0, "2026-01-05 00:00:00",
                ),
                # Ремикс — другой ключ названия, не сливается.
                (
                    "tr_remix", "al_2", "ar_animal", "Три полоски (Krot Remix)", None,
                    None, None, 263, None, None, None, None, 0, "2026-01-06 00:00:00",
                ),
                # Кластер B: у меньшего id есть файл, но меньше связей.
                (
                    "tr_b1", "al_3", "ar_splin", "Выхода нет", 5, 1, 1998, 200, 12345,
                    "mp3", "audio/mpeg", 320, 0, "2025-01-01 00:00:00",
                ),
                (
                    "tr_b2", None, "ar_splin", "Выхода нет", None, None, None, 205,
                    None, None, None, None, 0, "2026-01-02 00:00:00",
                ),
                # Непричастный трек — должен пережить миграцию как есть.
                (
                    "tr_other", "al_3", "ar_kino", "Звезда по имени Солнце", 1, None,
                    1989, 230, None, None, None, None, 0, "2026-01-01 00:00:00",
                ),
            ],
        )

        # Лайки/дизлайки кластера A: у кого-то побеждает более позднее действие,
        # у третьего — ровно одно время, и тогда сильнее дизлайк.
        conn.executemany(
            "INSERT INTO likes(user_id, track_id, created_at) VALUES(?, ?, ?)",
            [
                ("u1", "tr_263", "2026-03-01 08:00:00"),
                ("u2", "tr_231", "2026-03-01 09:00:00"),
                ("u3", "tr_263", "2026-03-01 10:00:00"),
                ("u1", "tr_b2", "2026-03-02 12:00:00"),
                ("u1", "tr_remix", "2026-03-02 12:00:00"),
            ],
        )
        conn.executemany(
            "INSERT INTO dislikes(user_id, track_id, created_at) VALUES(?, ?, ?)",
            [
                ("u1", "tr_231", "2026-03-01 09:00:00"),
                ("u2", "tr_263", "2026-03-01 08:00:00"),
                ("u3", "tr_231", "2026-03-01 10:00:00"),
            ],
        )

        # История: пять прослушиваний канона и одно у дубля.
        conn.executemany(
            "INSERT INTO plays(user_id, track_id, played_at, seconds, completed) "
            "VALUES(?, ?, ?, ?, ?)",
            [
                ("u1", "tr_263", "2026-04-01 10:00:00", 180, 0),
                ("u1", "tr_263", "2026-04-01 11:00:00", 240, 1),
                ("u2", "tr_263", "2026-04-02 10:00:00", 200, 1),
                ("u2", "tr_263", "2026-04-02 11:00:00", 210, 1),
                ("u3", "tr_263", "2026-04-03 10:00:00", 100, 0),
                ("u2", "tr_231", "2026-04-04 10:00:00", 231, 1),
                ("u1", "tr_b2", "2026-04-05 10:00:00", 205, 1),
            ],
        )
        conn.executemany(
            "INSERT INTO listens(user_id, track_id, played_at, seconds, completed, source) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            [
                ("u1", "tr_263", "2026-04-01 10:00:00", 180, 0, "web"),
                ("u1", "tr_263", "2026-04-01 11:00:00", 263, 1, "web"),
                ("u2", "tr_263", "2026-04-02 10:00:00", 200, 1, "phone"),
                ("u2", "tr_231", "2026-04-04 10:00:00", 231, 1, "web"),
            ],
        )

        conn.executemany(
            "INSERT INTO playlists(id, user_id, name) VALUES(?, ?, ?)",
            [("pl_1", "u1", "Дорога"), ("pl_2", "u2", "Второй")],
        )
        conn.executemany(
            "INSERT INTO playlist_items(playlist_id, track_id, position) VALUES(?, ?, ?)",
            [
                ("pl_1", "tr_263", 0),
                ("pl_1", "tr_231", 1),
                ("pl_1", "tr_live", 2),
                ("pl_1", "tr_other", 3),
                ("pl_2", "tr_b1", 0),
                ("pl_2", "tr_other", 1),
            ],
        )

        conn.executemany(
            "INSERT INTO blobs(hash, size, suffix) VALUES(?, ?, ?)",
            [(BLOB_A, 1000, "mp3"), (BLOB_B, 2000, "flac")],
        )
        conn.executemany(
            "INSERT INTO track_blobs(track_id, hash, is_verified) VALUES(?, ?, ?)",
            [("tr_263", BLOB_A, 1), ("tr_231", BLOB_B, 0)],
        )
        conn.executemany(
            "INSERT INTO sources(track_id, provider, ref, quality) VALUES(?, ?, ?, ?)",
            [
                ("tr_263", "deezer", "prev", "preview"),
                ("tr_231", "deezer", "prev", "preview"),
                ("tr_231", "hitmo", "https://hitmo/1", "full"),
            ],
        )
        conn.executemany(
            "INSERT INTO source_streams(track_id, provider, url, last_ok_at) "
            "VALUES(?, ?, ?, ?)",
            [
                ("tr_263", "youtube", "https://y/1", "2026-01-01 00:00:00"),
                ("tr_231", "hitmo", "https://h/1", "2026-02-01 00:00:00"),
            ],
        )
        conn.executemany(
            "INSERT INTO jobs(user_id, kind, payload, state) VALUES(?, ?, ?, ?)",
            [
                ("u1", "download", '{"track_id": "tr_231", "title": "Три полоски"}', "done"),
                ("u1", "download", '{"track_id": "tr_231", "title": "Три полоски"}', "pending"),
                ("u1", "retag", '{"track_id": "tr_231"}', "pending"),
            ],
        )
    return path


@pytest.fixture()
def migrated_db(tmp_path) -> Path:
    path = build_v11(tmp_path / "dmu.db")
    init_db(path)
    return path


def _track_ids(conn: sqlite3.Connection) -> set[str]:
    return {row["id"] for row in conn.execute("SELECT id FROM tracks")}


def test_v11_to_v12_creates_tables_and_is_idempotent_schema(migrated_db, tmp_path):
    fresh = tmp_path / "fresh.db"
    init_db(fresh)
    with connect(migrated_db) as old, connect(fresh) as new:
        assert old.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert SCHEMA_VERSION >= 12
        for table in ("track_keys", "track_aliases"):
            old_cols = [(row[1], row[2], row[3], row[4], row[5]) for row in old.execute(f"PRAGMA table_info({table})")]
            new_cols = [(row[1], row[2], row[3], row[4], row[5]) for row in new.execute(f"PRAGMA table_info({table})")]
            assert old_cols == new_cols
        names_old = {
            row[0]
            for row in old.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        }
        names_new = {
            row[0]
            for row in new.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        }
        assert names_old == names_new


def test_backup_is_taken_before_migration_with_old_data(migrated_db):
    backups = list(migrated_db.parent.glob("dmu.db.pre-v12-*"))
    assert len(backups) == 1
    with connect(backups[0]) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 11
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 8
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'track_keys'"
        ).fetchone() is None


def test_fresh_database_gets_no_pre_migration_backup(tmp_path):
    fresh = tmp_path / "fresh.db"
    init_db(fresh)
    assert not list(tmp_path.glob("fresh.db.pre-v12-*"))


def test_clusters_merge_and_out_of_window_and_remix_stay(migrated_db):
    with connect(migrated_db) as conn:
        assert _track_ids(conn) == {"tr_263", "tr_far", "tr_remix", "tr_b2", "tr_other"}


def test_canonical_wins_by_links_not_by_file_or_id(migrated_db):
    with connect(migrated_db) as conn:
        aliases = {
            row["alias_id"]: row["track_id"]
            for row in conn.execute("SELECT alias_id, track_id FROM track_aliases")
        }
    assert aliases == {
        "tr_231": "tr_263",
        "tr_live": "tr_263",
        "tr_b1": "tr_b2",
    }


def test_reactions_become_ternary_latest_wins_tie_dislike(migrated_db):
    with connect(migrated_db) as conn:
        likes = [
            (row["user_id"], row["track_id"], row["created_at"])
            for row in conn.execute("SELECT * FROM likes ORDER BY user_id, track_id")
        ]
        dislikes = [
            (row["user_id"], row["track_id"], row["created_at"])
            for row in conn.execute("SELECT * FROM dislikes ORDER BY user_id, track_id")
        ]

    assert likes == [
        ("u1", "tr_b2", "2026-03-02 12:00:00"),
        ("u1", "tr_remix", "2026-03-02 12:00:00"),
        ("u2", "tr_263", "2026-03-01 09:00:00"),
    ]
    assert dislikes == [
        ("u1", "tr_263", "2026-03-01 09:00:00"),
        ("u3", "tr_263", "2026-03-01 10:00:00"),
    ]
    # Взаимоисключающие состояния: ни у кого нет одновременно лайка и дизлайка.
    like_users = {(u, t) for u, t, _ in likes}
    dislike_users = {(u, t) for u, t, _ in dislikes}
    assert not (like_users & dislike_users)


def test_history_sources_and_streams_move_to_canonical(migrated_db):
    with connect(migrated_db) as conn:
        plays = dict(
            conn.execute("SELECT track_id, COUNT(*) FROM plays GROUP BY track_id").fetchall()
        )
        listens = dict(
            conn.execute("SELECT track_id, COUNT(*) FROM listens GROUP BY track_id").fetchall()
        )
        sources = [
            (row["track_id"], row["provider"], row["ref"])
            for row in conn.execute(
                "SELECT track_id, provider, ref FROM sources ORDER BY track_id, provider"
            )
        ]
        streams = [
            (row["track_id"], row["provider"])
            for row in conn.execute(
                "SELECT track_id, provider FROM source_streams ORDER BY track_id, provider"
            )
        ]

    assert plays == {"tr_263": 6, "tr_b2": 1}
    assert listens == {"tr_263": 4}
    assert sources == [
        ("tr_263", "deezer", "prev"),
        ("tr_263", "hitmo", "https://hitmo/1"),
    ]
    assert streams == [("tr_263", "hitmo"), ("tr_263", "youtube")]


def test_playlist_duplicates_collapse_and_positions_renumber(migrated_db):
    with connect(migrated_db) as conn:
        items = {
            playlist_id: [
                (row["position"], row["track_id"])
                for row in conn.execute(
                    "SELECT position, track_id FROM playlist_items "
                    "WHERE playlist_id = ? ORDER BY position",
                    (playlist_id,),
                )
            ]
            for playlist_id in ("pl_1", "pl_2")
        }
    assert items["pl_1"] == [(0, "tr_263"), (1, "tr_other")]
    assert items["pl_2"] == [(0, "tr_b2"), (1, "tr_other")]


def test_legacy_network_and_job_tables_are_dropped(migrated_db):
    with connect(migrated_db) as conn:
        names = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    assert not ({"jobs", "peers", "peer_blobs", "blobs", "track_blobs", "rtc_signals"} & names)


def test_canonical_metadata_filled_from_duplicates(migrated_db):
    with connect(migrated_db) as conn:
        canonical_a = conn.execute("SELECT * FROM tracks WHERE id = 'tr_263'").fetchone()
        canonical_b = conn.execute("SELECT * FROM tracks WHERE id = 'tr_b2'").fetchone()

    # Свои поля канона не тронуты, пустые добираются с дублей.
    assert canonical_a["album_id"] == "al_1"
    assert canonical_a["duration"] == 263
    assert canonical_a["year"] == 2010
    assert canonical_a["is_uncensored"] == 1

    # tr_b2 победил по связям, хотя у tr_b1 был файл и меньший id.
    assert canonical_b["album_id"] == "al_3"
    assert canonical_b["track_no"] == 5
    assert canonical_b["disc_no"] == 1
    assert canonical_b["year"] == 1998
    assert canonical_b["duration"] == 205
    assert canonical_b["suffix"] == "mp3"
    assert canonical_b["size"] == 12345


def test_track_keys_backfilled_for_all_remaining_tracks(migrated_db):
    with connect(migrated_db) as conn:
        keys = {
            row["track_id"]: (row["artist_key"], row["title_key"])
            for row in conn.execute("SELECT track_id, artist_key, title_key FROM track_keys")
        }
    assert set(keys) == {"tr_263", "tr_far", "tr_remix", "tr_b2", "tr_other"}
    assert keys["tr_263"] == ("animal джаz", "три полоски")
    assert keys["tr_far"] == ("animal джаz", "три полоски")
    assert keys["tr_remix"] == ("animal джаz", "три полоски krot remix")
    assert keys["tr_b2"] == ("сплин", "выхода нет")


def test_foreign_keys_are_clean_after_migration(migrated_db):
    with connect(migrated_db) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_migration_rerun_changes_nothing(migrated_db):
    def snapshot(conn: sqlite3.Connection) -> dict[str, list[tuple]]:
        tables = (
            "tracks",
            "likes",
            "dislikes",
            "plays",
            "listens",
            "playlist_items",
            "sources",
            "source_streams",
            "track_keys",
            "track_aliases",
        )
        return {
            table: [
                tuple(row)
                for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")
            ]
            for table in tables
        }

    with connect(migrated_db) as conn:
        before = snapshot(conn)
    with connect(migrated_db) as conn:
        db._migrate_v12(conn)
        after = snapshot(conn)
    assert after == before
    assert len(list(migrated_db.parent.glob("dmu.db.pre-v12-*"))) == 1
