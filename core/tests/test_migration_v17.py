"""Миграция v16 → v17: номер выпуска `episode_number` в podcast_episodes."""

from __future__ import annotations

from pathlib import Path

from app.db import SCHEMA_VERSION, connect, init_db
from test_migration_v9 import shape


def build_v16(path: Path) -> Path:
    init_db(path)
    with connect(path) as conn:
        # Возвращаем podcast_episodes к форме v16 (без episode_number) и
        # откатываем версию, сохраняя данные для проверки переноса.
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("ALTER TABLE podcast_episodes DROP COLUMN episode_number")
        conn.execute("PRAGMA user_version = 16")
        conn.execute(
            "INSERT INTO podcast_shows(id, title) VALUES('pd_1', 'Шоу')"
        )
        conn.execute(
            "INSERT INTO podcast_episodes(id, show_id, title, audio_url) "
            "VALUES('pe_1', 'pd_1', 'Выпуск', 'https://cdn.test/ep1.mp3')"
        )
    return path


def test_v16_to_v17_adds_episode_number_and_keeps_rows(tmp_path):
    old = build_v16(tmp_path / "old.db")
    fresh = tmp_path / "fresh.db"
    init_db(old)
    init_db(fresh)

    with connect(old) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 17
        assert "episode_number" in [row[1] for row in conn.execute("PRAGMA table_info(podcast_episodes)")]
        row = conn.execute(
            "SELECT id, title, audio_url, episode_number FROM podcast_episodes WHERE id = 'pe_1'"
        ).fetchone()
        assert row["title"] == "Выпуск"
        assert row["audio_url"] == "https://cdn.test/ep1.mp3"
        assert row["episode_number"] is None

    with connect(old) as migrated, connect(fresh) as new:
        assert shape(migrated, "podcast_episodes") == shape(new, "podcast_episodes")

    # Повторный запуск безопасен.
    init_db(old)
    with connect(old) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM podcast_episodes").fetchone()[0] == 1
