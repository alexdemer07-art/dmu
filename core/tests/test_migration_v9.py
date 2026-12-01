"""Миграция v8 → v9: таблицы рекомендаций.

`artist_tags` — метки жанров, `dislikes` — постоянный запрет, `wave_sessions` —
живая сессия вечера. Тест держит форму таблиц, ключи, каскады и повторный
прогон: миграция обязана пережить запуск поверх боевой базы.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from app.db import MIGRATIONS, SCHEMA_VERSION, connect, init_db
from test_migration_v8 import build_v7


def build_v8(path: Path) -> Path:
    """База ровно в том виде, в каком её оставил дашборд прослушиваний."""
    build_v7(path)
    with connect(path) as conn:
        for step in MIGRATIONS[8]:
            conn.execute(step)  # type: ignore[arg-type]
        conn.execute("PRAGMA user_version = 8")
    return path


def shape(conn: sqlite3.Connection, table: str) -> list[tuple]:
    return [
        (row[1], row[2], row[3], row[4], row[5])
        for row in conn.execute(f"PRAGMA table_info({table})")
    ]


@pytest.fixture()
def fresh_db(tmp_path) -> Path:
    path = tmp_path / "fresh.db"
    init_db(path)
    return path


@pytest.fixture()
def migrated_db(tmp_path) -> Path:
    path = build_v8(tmp_path / "dmu.db")
    init_db(path)
    return path


def test_v8_to_v9_adds_recommendation_tables(migrated_db):
    with connect(migrated_db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 9
        for table in ("artist_tags", "dislikes", "wave_sessions"):
            assert shape(conn, table), f"нет таблицы {table}"


def test_shapes_match_fresh_schema(migrated_db, fresh_db):
    with connect(migrated_db) as old, connect(fresh_db) as new:
        for table in ("artist_tags", "dislikes", "wave_sessions"):
            assert shape(old, table) == shape(new, table), table


def test_existing_data_survives_the_migration(migrated_db):
    with connect(migrated_db) as conn:
        plays = conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0]
        likes = conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0]
        assert plays > 0 and likes > 0, "фикстура должна принести данные"
        assert conn.execute("SELECT COUNT(*) FROM dislikes").fetchone()[0] == 0


def test_dislike_is_one_per_user_and_track(migrated_db):
    with connect(migrated_db) as conn:
        pk = [row[1] for row in conn.execute("PRAGMA table_info(dislikes)") if row[5]]
        assert pk == ["user_id", "track_id"]

        conn.execute("INSERT INTO dislikes(user_id, track_id) VALUES('u_owner', 'tr_1')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO dislikes(user_id, track_id) VALUES('u_owner', 'tr_1')")
        conn.rollback()


def test_dislike_dies_with_track_and_with_user(migrated_db):
    with connect(migrated_db) as conn:
        conn.execute("INSERT INTO tracks(id, title) VALUES('tr_doomed', 'Doomed')")
        conn.execute("INSERT INTO dislikes(user_id, track_id) VALUES('u_owner', 'tr_doomed')")
        conn.execute("DELETE FROM tracks WHERE id = 'tr_doomed'")
        assert conn.execute("SELECT COUNT(*) FROM dislikes").fetchone()[0] == 0

        existing = conn.execute("SELECT id FROM tracks LIMIT 1").fetchone()["id"]
        conn.execute("INSERT INTO dislikes(user_id, track_id) VALUES('u_owner', ?)", (existing,))
        conn.execute("DELETE FROM users WHERE id = 'u_owner'")
        assert conn.execute("SELECT COUNT(*) FROM dislikes").fetchone()[0] == 0
        conn.rollback()


def test_session_is_one_row_per_user_and_json_survives(migrated_db):
    with connect(migrated_db) as conn:
        pk = [row[1] for row in conn.execute("PRAGMA table_info(wave_sessions)") if row[5]]
        assert pk == ["user_id"]

        state = {"anchor": "tr_1", "boosts": {"artist:ar_1": 0.3}, "skips": []}
        conn.execute(
            "INSERT INTO wave_sessions(user_id, state) VALUES(?, ?)",
            ("u_owner", json.dumps(state)),
        )
        stored = conn.execute(
            "SELECT state FROM wave_sessions WHERE user_id = 'u_owner'"
        ).fetchone()["state"]
        assert json.loads(stored) == state

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO wave_sessions(user_id, state) VALUES('u_owner', '{}')"
            )
        conn.rollback()


def test_new_tables_die_with_their_artist(migrated_db):
    with connect(migrated_db) as conn:
        conn.execute(
            "INSERT INTO artist_tags(artist_id, tags) VALUES('ar_1', ?)",
            (json.dumps(["rock"]),),
        )
        conn.execute("DELETE FROM artists WHERE id = 'ar_1'")
        assert conn.execute("SELECT COUNT(*) FROM artist_tags").fetchone()[0] == 0
        conn.rollback()


def test_migration_is_idempotent(migrated_db):
    with connect(migrated_db) as conn:
        existing = conn.execute("SELECT id FROM tracks LIMIT 1").fetchone()["id"]
        conn.execute("INSERT INTO dislikes(user_id, track_id) VALUES('u_owner', ?)", (existing,))

    init_db(migrated_db)
    init_db(migrated_db)

    with connect(migrated_db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        rows = conn.execute("SELECT track_id FROM dislikes").fetchall()

    assert [row["track_id"] for row in rows] == [existing]
