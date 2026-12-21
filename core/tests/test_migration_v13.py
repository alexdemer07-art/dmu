"""Миграция v12 → v13: per-track метаданные, жанры и очередь обогащения.

Таблицы — кэш и рабочая очередь, а не пользовательские данные: внешних ключей
на `tracks` нет (кандидат может ещё не быть в каталоге), миграция только
добавляет таблицы и обязана быть идемпотентной.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db import SCHEMA_VERSION, connect, init_db
from test_migration_v9 import shape


def build_v12(path: Path) -> Path:
    """База ровно в том виде, в каком её оставила v12 (без таблиц v13)."""
    init_db(path)
    with connect(path) as conn:
        conn.execute("DROP TABLE track_enrich_queue")
        conn.execute("DROP TABLE track_genres")
        conn.execute("DROP TABLE track_sources")
        conn.execute("PRAGMA user_version = 12")
        conn.execute(
            "INSERT INTO users(id, username, display_name) VALUES('u1', 'user1', 'Первый')"
        )
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Artist')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_1', 'ar_1', 'Song', 200)"
        )
        conn.execute("INSERT INTO likes(user_id, track_id) VALUES('u1', 'tr_1')")
    return path


@pytest.fixture()
def fresh_db(tmp_path) -> Path:
    path = tmp_path / "fresh.db"
    init_db(path)
    return path


@pytest.fixture()
def migrated_db(tmp_path) -> Path:
    path = build_v12(tmp_path / "dmu.db")
    init_db(path)
    return path


def test_v12_to_v13_adds_track_tables(migrated_db):
    with connect(migrated_db) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        assert version == SCHEMA_VERSION
        assert version >= 13
        assert [row[1] for row in conn.execute("PRAGMA table_info(track_sources)")] == [
            "track_id",
            "provider",
            "ref",
            "payload",
            "fetched_at",
        ]
        assert [row[1] for row in conn.execute("PRAGMA table_info(track_genres)")] == [
            "track_id",
            "kind",
            "name",
            "source",
            "weight",
            "is_primary",
            "updated_at",
        ]
        assert [row[1] for row in conn.execute("PRAGMA table_info(track_enrich_queue)")] == [
            "track_id",
            "title",
            "artist",
            "duration",
            "priority",
            "attempts",
            "created_at",
            "last_error",
        ]
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' "
            "AND name = 'idx_track_genres_name'"
        ).fetchone() is not None


def test_shapes_match_fresh_schema(migrated_db, fresh_db):
    with connect(migrated_db) as old, connect(fresh_db) as new:
        for table in ("track_sources", "track_genres", "track_enrich_queue"):
            assert shape(old, table) == shape(new, table), table


def test_existing_data_survives_the_migration(migrated_db):
    with connect(migrated_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM track_sources").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM track_genres").fetchone()[0] == 0


def test_track_tables_are_caches_without_foreign_keys(migrated_db):
    with connect(migrated_db) as conn:
        conn.execute(
            "INSERT INTO track_sources(track_id, provider, payload) "
            "VALUES('tr_missing', 'youtube', '{\"tags\": []}')"
        )
        conn.execute(
            "INSERT INTO track_genres(track_id, kind, name, source, weight) "
            "VALUES('tr_missing', 'leaf', 'Phonk', 'youtube', 0.4)"
        )
        conn.execute(
            "INSERT INTO track_enrich_queue(track_id, title, artist, duration) "
            "VALUES('tr_missing', 'Song', 'Artist', 200)"
        )
        assert conn.execute(
            "SELECT COUNT(*) FROM track_sources WHERE track_id = 'tr_missing'"
        ).fetchone()[0] == 1


def test_migration_is_idempotent(migrated_db):
    with connect(migrated_db) as conn:
        conn.execute(
            "INSERT INTO track_sources(track_id, provider, payload) "
            "VALUES('tr_1', 'youtube', '{\"tags\": [\"phonk\"]}')"
        )
        conn.execute(
            "INSERT INTO track_genres(track_id, kind, name, source, weight, is_primary) "
            "VALUES('tr_1', 'leaf', 'Phonk', 'youtube', 0.4, 1)"
        )

    init_db(migrated_db)
    init_db(migrated_db)

    with connect(migrated_db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM track_sources").fetchone()[0] == 1
        row = conn.execute(
            "SELECT name, source, is_primary FROM track_genres WHERE track_id = 'tr_1'"
        ).fetchone()
    assert (row["name"], row["source"], row["is_primary"]) == ("Phonk", "youtube", 1)
