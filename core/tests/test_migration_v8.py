"""Миграция v7 → v8: журнал прослушиваний `listens`.

Тест держит то, что боевая база не должна заметить подмены: форма таблицы
совпадает со свежей базой, `plays` не тронут, повторный прогон безопасен
(на проде `init_db` выполняется при каждом старте сервиса).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.db import MIGRATIONS, SCHEMA_VERSION, connect, init_db
from test_migration_v7 import build_v6

COLUMNS = ("id", "user_id", "track_id", "played_at", "seconds", "completed", "source", "device")


def build_v7(path: Path) -> Path:
    build_v6(path)
    with connect(path) as conn:
        for step in MIGRATIONS[7]:
            conn.execute(step)  # type: ignore[arg-type]
        conn.execute("PRAGMA user_version = 7")
    return path


def shape(conn: sqlite3.Connection, table: str) -> list[tuple]:
    return [
        (row[1], row[2], row[3], row[4], row[5])
        for row in conn.execute(f"PRAGMA table_info({table})")
    ]


def test_v7_to_v8_creates_listens(tmp_path):
    path = build_v7(tmp_path / "dmu.db")

    init_db(path)

    with connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert [row[0] for row in shape(conn, "listens")] == list(COLUMNS)


def test_listens_matches_fresh_schema(tmp_path):
    migrated_path = build_v7(tmp_path / "migrated.db")
    fresh_path = tmp_path / "fresh.db"
    init_db(migrated_path)
    init_db(fresh_path)

    with connect(migrated_path) as old, connect(fresh_path) as new:
        assert shape(old, "listens") == shape(new, "listens")


def test_migration_keeps_plays_and_is_idempotent(tmp_path):
    path = build_v7(tmp_path / "dmu.db")
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO plays(user_id, track_id, seconds) VALUES('u_owner', 'tr_1', 120)"
        )

    init_db(path)
    init_db(path)

    with connect(path) as conn:
        rows = conn.execute("SELECT track_id, seconds FROM plays").fetchall()
        listens = conn.execute("SELECT COUNT(*) FROM listens").fetchone()[0]

    assert ("tr_1", 120) in [(row["track_id"], row["seconds"]) for row in rows]
    assert listens == 0
