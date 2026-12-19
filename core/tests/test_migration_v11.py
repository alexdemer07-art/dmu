"""Миграция v10 → v11: кэш жанров артистов `artist_genres`.

Таблица — кэш, а не данные пользователя: она не должна требовать строки в
`artists` (жанры нужны и для кандидатов, которых ещё нет в каталоге), а
повторный прогон миграции обязан быть безопасным.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db import MIGRATIONS, SCHEMA_VERSION, connect, init_db
from test_migration_v9 import build_v8, shape


def build_v10(path: Path) -> Path:
    """База ровно в том виде, в каком её оставила v10 (предпочтения артистов)."""
    build_v8(path)
    with connect(path) as conn:
        for target in (9, 10):
            for step in MIGRATIONS[target]:
                conn.execute(step)  # type: ignore[arg-type]
            conn.execute(f"PRAGMA user_version = {target}")
    return path


@pytest.fixture()
def fresh_db(tmp_path) -> Path:
    path = tmp_path / "fresh.db"
    init_db(path)
    return path


@pytest.fixture()
def migrated_db(tmp_path) -> Path:
    path = build_v10(tmp_path / "dmu.db")
    init_db(path)
    return path


def columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def test_v10_to_v11_adds_artist_genres(migrated_db):
    with connect(migrated_db) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        assert version == SCHEMA_VERSION
        assert version >= 11
        assert columns(conn, "artist_genres") == [
            "artist_id",
            "genres",
            "source",
            "fetched_at",
        ]


def test_shapes_match_fresh_schema(migrated_db, fresh_db):
    with connect(migrated_db) as old, connect(fresh_db) as new:
        assert shape(old, "artist_genres") == shape(new, "artist_genres")


def test_existing_data_survives_the_migration(migrated_db):
    with connect(migrated_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0] > 0
        assert conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0] > 0
        assert conn.execute("SELECT COUNT(*) FROM artist_genres").fetchone()[0] == 0


def test_artist_genres_is_a_cache_without_foreign_key(migrated_db):
    """Кандидат из Deezer может ещё не быть в `artists`: FK тут мешает."""
    with connect(migrated_db) as conn:
        conn.execute(
            "INSERT INTO artist_genres(artist_id, genres, source) "
            "VALUES('999999', '{\"leaves\": [], \"umbrellas\": []}', 'none')"
        )
        assert conn.execute("SELECT COUNT(*) FROM artist_genres").fetchone()[0] == 1

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO artist_genres(artist_id, genres, source) "
                "VALUES('999999', '{}', 'deezer')"
            )
        conn.rollback()


def test_migration_is_idempotent(migrated_db):
    with connect(migrated_db) as conn:
        conn.execute(
            "INSERT INTO artist_genres(artist_id, genres, source) "
            "VALUES('27', '{\"leaves\": [\"Rock\"], \"umbrellas\": [\"Rock & Alternative\"]}', 'deezer')"
        )

    init_db(migrated_db)
    init_db(migrated_db)

    with connect(migrated_db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        rows = conn.execute("SELECT genres, source FROM artist_genres").fetchall()

    assert len(rows) == 1
    assert rows[0]["source"] == "deezer"
