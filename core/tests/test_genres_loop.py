"""Фоновый добор жанров: все лайкнутые артисты всех пользователей, без повторов."""

from __future__ import annotations

import pytest

from app import genres
from app.config import Settings
from app.db import connect
from app.main import create_app

pytestmark = pytest.mark.anyio


def _prepare(tmp_path, secret_key) -> Settings:
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    create_app(settings)
    return settings


def _like(db, user_id: str, track_id: int, artist_id: int, title: str):
    with connect(db) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO artists(id, name) VALUES(?, ?)",
            (f"ar_{artist_id}", f"Artist {artist_id}"),
        )
        conn.execute(
            "INSERT OR IGNORE INTO albums(id, artist_id, name) VALUES(?, ?, ?)",
            (f"al_{artist_id}", f"ar_{artist_id}", f"Album {artist_id}"),
        )
        conn.execute(
            "INSERT OR IGNORE INTO tracks(id, album_id, artist_id, title) VALUES(?, ?, ?, ?)",
            (f"tr_{track_id}", f"al_{artist_id}", f"ar_{artist_id}", title),
        )
        conn.execute(
            "INSERT OR IGNORE INTO likes(user_id, track_id, created_at) VALUES(?, ?, datetime('now'))",
            (user_id, f"tr_{track_id}"),
        )


async def test_resolve_liked_artists_covers_all_users_and_skips_fresh_cache(
    tmp_path, secret_key, monkeypatch
):
    settings = _prepare(tmp_path, secret_key)
    db = settings.db_path
    with connect(db) as conn:
        owner = conn.execute("SELECT id FROM users WHERE username='tester'").fetchone()["id"]
        conn.execute(
            "INSERT INTO users(id, username, role) VALUES('u_other', 'other', 'user')"
        )
    _like(db, owner, 1, 11, "Own Like")
    _like(db, "u_other", 2, 22, "Other Like")
    _like(db, owner, 3, 33, "Already Cached")
    genres._store(db, "33", genres.normalize(["Rock"], source="deezer"), "deezer")

    calls: list[str] = []

    async def fake_artist_genres(db_path, bare, name=""):
        calls.append(bare)
        data = genres.normalize(["Rock"], source="deezer")
        genres._store(db_path, bare, data, "deezer")
        return data

    monkeypatch.setattr(genres, "artist_genres", fake_artist_genres)

    unresolved = genres.unresolved_liked_artists(db)
    assert {bare for bare, _ in unresolved} == {"11", "22"}

    assert await genres.resolve_liked_artists(db, limit=10) == 2
    assert set(calls) == {"11", "22"}
    assert genres.unresolved_liked_artists(db) == []
    assert await genres.resolve_liked_artists(db, limit=10) == 0
    assert genres.cached_genres(db, "11")["umbrellas"] == ["Rock & Alternative"]
    assert genres.cached_genres(db, "33") is not None
