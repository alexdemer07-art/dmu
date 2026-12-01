"""Миграция v6 → v7: таблица `source_streams` — кэш прямых ссылок на аудио.

Ссылка на источник живёт часами и привязана к IP сервера, поэтому она лежит
в базе строкой, а не в файле: аудио на диск сервера не попадает вообще.
Тест держит форму таблицы (совпадение со свежей базой), ключ `(track_id,
provider)`, каскад от `tracks` и идемпотентность повторного прогона.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db import MIGRATIONS, SCHEMA_VERSION, connect, init_db
from test_migration_v4 import build_v3

COLUMNS = (
    "track_id",
    "provider",
    "url",
    "mime",
    "size",
    "bitrate",
    "expires_at",
    "last_ok_at",
    "last_error",
)


def build_v6(path: Path) -> Path:
    """База ровно в том виде, в каком её оставляет v6 на проде."""
    build_v3(path)
    with connect(path) as conn:
        for step in MIGRATIONS[4]:
            step(conn)  # type: ignore[operator]
        for step in MIGRATIONS[5]:
            conn.execute(step)  # type: ignore[arg-type]
        for step in MIGRATIONS[6]:
            step(conn)  # type: ignore[operator]
        conn.execute("PRAGMA user_version = 6")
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
    path = build_v6(tmp_path / "dmu.db")
    init_db(path)
    return path


def test_v6_to_v7_creates_source_streams(migrated_db):
    with connect(migrated_db) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        assert version == SCHEMA_VERSION
        assert [row[0] for row in shape(conn, "source_streams")] == list(COLUMNS)


def test_source_streams_matches_fresh_schema(migrated_db, fresh_db):
    with connect(migrated_db) as old, connect(fresh_db) as new:
        migrated = shape(old, "source_streams")
        assert migrated, "в мигрированной базе нет source_streams"
        assert migrated == shape(new, "source_streams")


def test_primary_key_is_track_and_provider(migrated_db):
    """Одна ссылка на провайдера: у YouTube и HitMo ключи разные."""
    with connect(migrated_db) as conn:
        pk = [row[1] for row in conn.execute("PRAGMA table_info(source_streams)") if row[5]]
        assert pk == ["track_id", "provider"]

        conn.execute(
            "INSERT INTO source_streams(track_id, provider, url) "
            "VALUES('tr_1', 'hitmo', 'https://ru.hitmoz.org/get/music/1.mp3')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO source_streams(track_id, provider, url) "
                "VALUES('tr_1', 'hitmo', 'https://ru.hitmoz.org/get/music/2.mp3')"
            )
        conn.rollback()


def test_stream_dies_with_track(migrated_db):
    with connect(migrated_db) as conn:
        conn.execute(
            "INSERT INTO source_streams(track_id, provider, url) "
            "VALUES('tr_2', 'youtube', 'https://rr1.googlevideo.com/x')"
        )
        conn.execute("DELETE FROM tracks WHERE id = 'tr_2'")
        left = conn.execute("SELECT COUNT(*) AS n FROM source_streams").fetchone()["n"]

    assert left == 0


def test_migration_is_idempotent(migrated_db):
    with connect(migrated_db) as conn:
        conn.execute(
            "INSERT INTO source_streams(track_id, provider, url, expires_at) "
            "VALUES('tr_1', 'hitmo', 'https://ru.hitmoz.org/get/music/1.mp3', '2026-11-21 18:00:00')"
        )

    init_db(migrated_db)
    init_db(migrated_db)

    with connect(migrated_db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        rows = conn.execute("SELECT track_id, provider, url FROM source_streams").fetchall()

    assert [(row["track_id"], row["provider"], row["url"]) for row in rows] == [
        ("tr_1", "hitmo", "https://ru.hitmoz.org/get/music/1.mp3")
    ]
