"""Миграция v15 → v16: аддитивные таблицы подкастов."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.db import SCHEMA_VERSION, connect, init_db
from test_migration_v9 import shape

PODCAST_TABLES = (
    "podcast_shows",
    "podcast_episodes",
    "podcast_favorites",
    "podcast_progress",
)


def build_v15(path: Path) -> Path:
    init_db(path)
    with connect(path) as conn:
        for table in ("podcast_progress", "podcast_favorites", "podcast_episodes", "podcast_shows"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("PRAGMA user_version = 15")
        conn.execute(
            "INSERT INTO users(id, username, display_name) VALUES('u1', 'user1', 'Первый')"
        )
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Artist')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_1', 'ar_1', 'Song', 200)"
        )
        conn.execute("INSERT INTO likes(user_id, track_id) VALUES('u1', 'tr_1')")
        conn.execute(
            "INSERT INTO stats_daily(user_id, day, track_id, plays, seconds) "
            "VALUES('u1', '2026-12-22', 'tr_1', 1, 200)"
        )
    return path


@pytest.fixture()
def fresh_db(tmp_path) -> Path:
    path = tmp_path / "fresh.db"
    init_db(path)
    return path


@pytest.fixture()
def migrated_db(tmp_path) -> Path:
    path = build_v15(tmp_path / "dmu.db")
    init_db(path)
    return path


def test_v15_to_v16_adds_podcast_tables(migrated_db):
    with connect(migrated_db) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        assert version == SCHEMA_VERSION >= 16
        for table in PODCAST_TABLES:
            assert conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
            ).fetchone() is not None, table
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' "
            "AND name = 'idx_podcast_episodes_show'"
        ).fetchone() is not None
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' "
            "AND name = 'idx_podcast_progress_user'"
        ).fetchone() is not None


def test_shapes_match_fresh_schema(migrated_db, fresh_db):
    with connect(migrated_db) as old, connect(fresh_db) as new:
        for table in PODCAST_TABLES:
            assert shape(old, table) == shape(new, table), table


def test_existing_data_survives_and_repeat_is_idempotent(migrated_db):
    init_db(migrated_db)
    with connect(migrated_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM users WHERE id = 'u1'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM likes WHERE user_id = 'u1'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM stats_daily WHERE user_id = 'u1'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM podcast_shows").fetchone()[0] == 0


def test_podcast_foreign_keys_cascade(migrated_db):
    with connect(migrated_db) as conn:
        conn.execute(
            "INSERT INTO podcast_shows(id, title, feed_url) "
            "VALUES('pd_1', 'Show', 'https://example.test/rss.xml')"
        )
        conn.execute(
            "INSERT INTO podcast_episodes(id, show_id, title, audio_url) "
            "VALUES('pe_1', 'pd_1', 'Episode', 'https://cdn.test/ep1.mp3')"
        )
        conn.execute("INSERT INTO podcast_favorites(user_id, show_id) VALUES('u1', 'pd_1')")
        conn.execute(
            "INSERT INTO podcast_progress(user_id, episode_id, position_ms, duration_ms) "
            "VALUES('u1', 'pe_1', 1000, 60000)"
        )
        conn.execute("DELETE FROM podcast_shows WHERE id = 'pd_1'")
        assert conn.execute("SELECT COUNT(*) FROM podcast_episodes").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM podcast_favorites").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM podcast_progress").fetchone()[0] == 0
