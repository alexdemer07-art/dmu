"""Старый плейлист «Микс дня» удаляется на старте, чужие плейлисты остаются."""

from __future__ import annotations

from app.config import Settings
from app.db import LEGACY_MIX_PLAYLIST_NAME, connect, prune_legacy_mix_playlists
from app.main import create_app


def _prepare(tmp_path, secret_key) -> Settings:
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret-pass",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    create_app(settings)
    return settings


def test_only_legacy_mix_playlist_is_deleted(tmp_path, secret_key):
    settings = _prepare(tmp_path, secret_key)
    with connect(settings.db_path) as conn:
        user_id = conn.execute("SELECT id FROM users").fetchone()["id"]
        conn.execute(
            "INSERT INTO artists(id, name) VALUES('ar_1', 'Artist')"
        )
        conn.execute(
            "INSERT INTO albums(id, artist_id, name) VALUES('al_1', 'ar_1', 'Album')"
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title) VALUES('tr_1', 'al_1', 'ar_1', 'Song')"
        )
        conn.execute(
            "INSERT INTO playlists(id, user_id, name) VALUES('pl_mix', ?, ?)",
            (user_id, LEGACY_MIX_PLAYLIST_NAME),
        )
        conn.execute(
            "INSERT INTO playlists(id, user_id, name) VALUES('pl_keep', ?, 'Мой плейлист')",
            (user_id,),
        )
        conn.execute(
            "INSERT INTO playlist_items(playlist_id, track_id, position) VALUES('pl_mix', 'tr_1', 0)"
        )
        conn.execute(
            "INSERT INTO playlist_items(playlist_id, track_id, position) VALUES('pl_keep', 'tr_1', 0)"
        )

    assert prune_legacy_mix_playlists(settings.db_path) == 1
    with connect(settings.db_path) as conn:
        names = [row["name"] for row in conn.execute("SELECT name FROM playlists")]
        mix_items = conn.execute(
            "SELECT COUNT(*) AS n FROM playlist_items WHERE playlist_id = 'pl_mix'"
        ).fetchone()["n"]
        keep_items = conn.execute(
            "SELECT COUNT(*) AS n FROM playlist_items WHERE playlist_id = 'pl_keep'"
        ).fetchone()["n"]

    assert names == ["Мой плейлист"]
    assert mix_items == 0  # каскад ON DELETE CASCADE
    assert keep_items == 1
    assert prune_legacy_mix_playlists(settings.db_path) == 0  # идемпотентно
