"""Личная библиотека: альбомы и артисты только из лайков пользователя, без дублей изданий."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import library
from app.config import Settings
from app.db import connect
from app.main import create_app

pytestmark = pytest.mark.anyio


@pytest.fixture()
def settings(tmp_path, secret_key) -> Settings:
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


@pytest.fixture()
def db(settings):
    return settings.db_path


@pytest.fixture()
def client(settings) -> TestClient:
    return TestClient(create_app(settings))


def auth() -> dict:
    return {"u": "tester", "p": "secret", "v": "1.15.0", "c": "test", "f": "json"}


def owner(db) -> str:
    with connect(db) as conn:
        return conn.execute("SELECT id FROM users WHERE username = 'tester'").fetchone()["id"]


def other_user(db) -> str:
    with connect(db) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users(id, username, role) VALUES('u_other', 'other', 'user')"
        )
    return "u_other"


def seed_album(
    db,
    album_id: int,
    artist_id: int,
    artist: str,
    album: str,
    *,
    year: int | None = 2000,
    liked_tracks: int = 1,
    extra_tracks: int = 0,
    like_user: str | None = None,
    like_time: str = "2026-01-01 00:00:00",
):
    with connect(db) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO artists(id, name) VALUES(?, ?)",
            (f"ar_{artist_id}", artist),
        )
        conn.execute(
            "INSERT OR IGNORE INTO albums(id, artist_id, name, year) VALUES(?, ?, ?, ?)",
            (f"al_{album_id}", f"ar_{artist_id}", album, year),
        )
        for i in range(max(liked_tracks, 0)):
            tid = f"tr_{album_id}_{i}"
            conn.execute(
                "INSERT OR IGNORE INTO tracks(id, album_id, artist_id, title, duration) "
                "VALUES(?, ?, ?, ?, 200)",
                (tid, f"al_{album_id}", f"ar_{artist_id}", f"Song {i}"),
            )
            if like_user:
                conn.execute(
                    "INSERT OR IGNORE INTO likes(user_id, track_id, created_at) VALUES(?, ?, ?)",
                    (like_user, tid, like_time),
                )
        for i in range(extra_tracks):
            tid = f"tr_{album_id}_x{i}"
            conn.execute(
                "INSERT OR IGNORE INTO tracks(id, album_id, artist_id, title, duration) "
                "VALUES(?, ?, ?, ?, 200)",
                (tid, f"al_{album_id}", f"ar_{artist_id}", f"Extra {i}"),
            )


def test_album_group_key_merges_editions_remasters_and_transliterations():
    base = library.album_group_key("t.A.T.u.", "200 По Встречной")
    assert library.album_group_key("t.A.T.u.", "200 Po Vstrechnoy") == base
    assert library.album_group_key("T.A.T.U.", "200 По Встречной (Remastered)") == base
    assert library.album_group_key("T.A.T.U.", "200 По Встречной (Deluxe Edition)") == base
    # Разные артисты с одинаковым названием — не один альбом.
    assert library.album_group_key("Другой", "200 По Встречной") != base
    # Разные альбомы одного артиста — разные.
    assert library.album_group_key("t.A.T.u.", "Люди Инвалиды") != base


async def test_albums_are_user_scoped_and_deduplicated(db):
    seed_album(db, 1, 27, "t.A.T.u.", "200 По Встречной", like_user=owner(db))
    seed_album(
        db, 2, 27, "t.A.T.u.", "200 Po Vstrechnoy (Remastered)",
        extra_tracks=5, like_user=owner(db),
    )
    seed_album(db, 3, 27, "t.A.T.u.", "Люди Инвалиды", like_user=owner(db))
    # Альбом другого пользователя не виден первому.
    seed_album(db, 4, 27, "t.A.T.u.", "Чужой Альбом", like_user=other_user(db))
    # Альбом, который просто лежит в каталоге без лайков, в библиотеку не входит.
    seed_album(db, 5, 28, "Other", "Random Catalog Album")

    mine = library.personal_albums(db, owner(db), sort="alphabeticalByName")
    ids = [a["id"] for a in mine]
    assert "al_1" in ids or "al_2" in ids
    assert sum(1 for album_id in ids if album_id in ("al_1", "al_2")) == 1
    assert "al_3" in ids
    assert "al_4" not in ids
    assert "al_5" not in ids
    # Representative — где больше лайкнутых/треков? У al_1 лайкнутых 1, у al_2 1 + 5 extra → al_2.
    merged = next(a for a in mine if a["id"] in ("al_1", "al_2"))
    assert merged["songCount"] >= 5

    theirs = library.personal_albums(db, other_user(db))
    assert [a["id"] for a in theirs] == ["al_4"]


async def test_albums_sorting_and_pagination_after_dedupe(db):
    seed_album(db, 1, 1, "A", "Zeta", like_user=owner(db), like_time="2026-01-01 00:00:00")
    seed_album(db, 2, 1, "A", "Alpha", like_user=owner(db), like_time="2026-03-01 00:00:00")
    seed_album(db, 3, 1, "A", "Alpha (Deluxe)", like_user=owner(db), like_time="2026-02-01 00:00:00")
    seed_album(db, 4, 2, "B", "Beta", like_user=owner(db), like_time="2026-02-15 00:00:00")

    by_name = library.personal_albums(db, owner(db), sort="alphabeticalByName")
    assert [a["name"] for a in by_name] == ["Alpha", "Beta", "Zeta"] or [a["name"] for a in by_name] == ["Alpha (Deluxe)", "Beta", "Zeta"]
    assert len(by_name) == 3

    by_artist = library.personal_albums(db, owner(db), sort="alphabeticalByArtist")
    assert [a["artist"] for a in by_artist] == ["A", "A", "B"]

    newest = library.personal_albums(db, owner(db), sort="newest")
    assert newest[0]["name"] == "Alpha" or newest[0]["name"] == "Alpha (Deluxe)"
    # Последний лайк группы Alpha — март, он новее Beta (февраль) и Zeta (январь).
    assert newest[1]["name"] == "Beta" and newest[2]["name"] == "Zeta"

    page = library.personal_albums(db, owner(db), sort="newest", size=1, offset=1)
    assert len(page) == 1 and page[0]["name"] == "Beta"
    empty = library.personal_albums(db, "nobody")
    assert empty == []


async def test_albums_random_is_stable_within_the_day(db):
    for i in range(6):
        seed_album(db, i + 1, 1, "A", f"Album {i}", like_user=owner(db))
    first = library.personal_albums(db, owner(db), sort="random", day="2026-12-19")
    second = library.personal_albums(db, owner(db), sort="random", day="2026-12-19")
    assert first == second
    assert len(first) == 6


async def test_artists_are_user_scoped_and_count_deduped_albums(db):
    seed_album(db, 1, 27, "t.A.T.u.", "200 По Встречной", like_user=owner(db))
    seed_album(db, 2, 27, "t.A.T.u.", "200 Po Vstrechnoy (Remastered)", like_user=owner(db))
    seed_album(db, 3, 27, "t.A.T.u.", "Люди Инвалиды", like_user=owner(db))
    seed_album(db, 4, 28, "AC/DC", "Highway To Hell", like_user=owner(db))
    seed_album(db, 5, 29, "No Likes", "Some Album")

    mine = library.personal_artists(db, owner(db))
    by_name = {a["name"]: a for a in mine}
    assert set(by_name) == {"t.A.T.u.", "AC/DC"}
    assert by_name["t.A.T.u."]["album_count"] == 2  # две версии схлопнуты в одну + другой альбом
    assert by_name["AC/DC"]["album_count"] == 1
    assert [a["name"] for a in library.personal_artists(db, other_user(db))] == []


async def test_album_list_and_artists_routes_use_personal_library(client, db):
    seed_album(db, 1, 27, "t.A.T.u.", "200 По Встречной", like_user=owner(db))
    seed_album(db, 2, 27, "t.A.T.u.", "200 Po Vstrechnoy (Remastered)", like_user=owner(db))
    seed_album(db, 3, 28, "AC/DC", "Highway To Hell", like_user=owner(db))
    seed_album(db, 9, 30, "Shelf Only", "Not Liked")

    body = client.get(
        "/rest/getAlbumList2", params={**auth(), "type": "alphabeticalByName", "size": 50}
    ).json()
    albums = body["subsonic-response"]["albumList2"]["album"]
    assert len(albums) == 2
    assert {a["artist"] for a in albums} == {"t.A.T.u.", "AC/DC"}
    assert all("coverArt" in a and "songCount" in a for a in albums)

    body = client.get("/rest/getArtists", params=auth()).json()
    groups = body["subsonic-response"]["artists"]["index"]
    names = [artist["name"] for group in groups for artist in group["artist"]]
    assert set(names) == {"t.A.T.u.", "AC/DC"}
    tatu = next(a for group in groups for a in group["artist"] if a["name"] == "t.A.T.u.")
    assert tatu["albumCount"] == 1
