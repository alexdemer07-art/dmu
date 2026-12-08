"""Каталог: нормализация ответов Deezer и кэш. Без сети — фикстуры вместо HTTP."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import catalog
from app.config import Settings
from app.db import connect, init_db
from app.main import create_app

TRACK_RAW = {
    "id": 3135556,
    "title": "Harder, Better, Faster, Stronger",
    "title_short": "Harder, Better, Faster, Stronger",
    "title_version": "",
    "duration": 224,
    "explicit_lyrics": False,
    "preview": "https://cdns-preview-d.dzcdn.net/stream/x.mp3",
    "artist": {"id": 27, "name": "Daft Punk"},
    "album": {"id": 302127, "title": "Discovery", "cover_medium": "https://e-cdns-images.dzcdn.net/cover/500x500.jpg"},
}

CLEAN_TRACK_RAW = {
    "id": 1,
    "title": "Some Song",
    "title_short": "Some Song",
    "title_version": "(Clean)",
    "duration": 200,
    "explicit_lyrics": True,
    "preview": None,
    "artist": {"id": 5, "name": "Someone"},
    "album": {"id": 6, "title": "Some Album"},
}


def test_track_item_normalizes_fields():
    item = catalog.track_item(TRACK_RAW)
    assert item["id"] == "3135556"
    assert item["artist"] == "Daft Punk"
    assert item["album"] == "Discovery"
    assert item["duration"] == 224
    assert item["explicit"] is False
    assert item["cover"].endswith(".jpg")


def test_track_item_marks_explicit():
    assert catalog.track_item(CLEAN_TRACK_RAW)["explicit"] is True


def test_album_item_extracts_year():
    item = catalog.album_item(
        {
            "id": 302127,
            "title": "Discovery",
            "artist": {"id": 27, "name": "Daft Punk"},
            "nb_tracks": 14,
            "release_date": "2001-03-07",
            "cover_medium": "https://x/y.jpg",
        }
    )
    assert item["year"] == "2001"
    assert item["tracks"] == 14


def test_cache_roundtrip_and_ttl(tmp_path):
    db = tmp_path / "dmu.db"
    init_db(db)
    catalog.cache_put(db, "key", {"data": [1, 2, 3]})
    assert catalog.cache_get(db, "key") == {"data": [1, 2, 3]}
    # TTL 0 секунд — запись считается протухшей.
    assert catalog.cache_get(db, "key", ttl=0) is None


@pytest.fixture()
def client(tmp_path, secret_key):
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    return TestClient(create_app(settings))


def auth_params() -> dict:
    return {"u": "tester", "p": "secret", "v": "1.15.0", "c": "test", "f": "json"}


def test_search_endpoint_uses_catalog(client, monkeypatch):
    async def fake_search(db_path: Path, query: str, limit: int = 25) -> dict:
        assert query == "daft punk"
        return {"query": query, "tracks": [catalog.track_item(TRACK_RAW)], "albums": [], "artists": []}

    monkeypatch.setattr(catalog, "search", fake_search)

    response = client.get("/api/search", params={**auth_params(), "q": "  daft punk  "})
    body = response.json()
    assert body["query"] == "daft punk"
    assert body["tracks"][0]["artist"] == "Daft Punk"


def test_search_endpoint_requires_auth(client):
    # Без логина — «не хватает параметра», с неверным паролем — «неверный логин/пароль».
    assert client.get("/api/search", params={"q": "queen"}).json()["subsonic-response"]["error"]["code"] == 10
    assert (
        client.get("/api/search", params={**auth_params(), "p": "wrong"}).json()["subsonic-response"]["error"]["code"]
        == 40
    )


def test_search_endpoint_reports_catalog_failure(client, monkeypatch):
    async def boom(*args, **kwargs):
        raise catalog.CatalogError("Deezer unavailable: timeout")

    monkeypatch.setattr(catalog, "search", boom)

    response = client.get("/api/search", params={**auth_params(), "q": "queen"})
    assert response.json() == {"status": "failed", "error": "Deezer unavailable: timeout"}


# --- Альбомный запрос: треки альбома первыми, версии рядом -------------------

def _raw_album(album_id, title, *, date="2024-11-15", tracks=11, artist_id=92, artist="Linkin Park"):
    return {
        "id": album_id,
        "title": title,
        "artist": {"id": artist_id, "name": artist},
        "nb_tracks": tracks,
        "release_date": date,
        "cover_medium": "https://cdn/cover.jpg",
    }


def _raw_track(track_id, title, album, album_id, *, artist_id=92, artist="Linkin Park"):
    return {
        "id": track_id,
        "title": title,
        "title_short": title,
        "duration": 200,
        "explicit_lyrics": False,
        "preview": f"https://cdn/{track_id}.mp3",
        "artist": {"id": artist_id, "name": artist},
        "album": {"id": album_id, "title": album, "cover_medium": "https://cdn/cover.jpg"},
    }


def test_album_match_ignores_lookalike_title():
    """«queen» — это артист, а не альбом «Queen Budapest»: иначе поиск врал бы."""
    lookalike = _raw_album(1, "Queen Budapest", artist_id=51, artist="Queen")
    assert catalog._album_target("queen", [lookalike]) is None
    assert catalog._album_core_tokens("Meteora 20th Anniversary Edition") == ["meteora"]
    assert catalog._album_core_tokens("From Zero (Deluxe Edition)") == ["from", "zero"]


@pytest.mark.anyio
async def test_search_puts_album_tracks_first(tmp_path, monkeypatch):
    """Запрос «from zero» — это альбом, а не одноимённая группа.

    Баг 2026-12-08: Deezer отдавал два вступления Linkin Park, а остальные
    треки альбома прятались за чужими исполнителями с тем же именем.
    """
    db = tmp_path / "dmu.db"
    init_db(db)

    albums = [
        _raw_album(100, "From Zero"),
        _raw_album(101, "From Zero: A Cappellas + Instrumentals", date="2024-11-14", tracks=21),
        _raw_album(102, "From Zero (Deluxe Edition)", date="2025-05-16", tracks=14),
        _raw_album(103, "One Nation Under", artist_id=77, artist="From Zero"),
    ]
    album_tracks = [
        _raw_track(1000 + i, f"Album track {i}", "From Zero", 100) for i in range(1, 12)
    ]
    search_tracks = [
        # Тот же трек, что и в альбоме: после склейки он должен быть один.
        _raw_track(1001, "Album track 1", "From Zero", 100),
        _raw_track(2000, "Check Ya", "One Nation Under", 103, artist_id=77, artist="From Zero"),
    ]

    async def fake_deezer(path, params, db_path, *, ttl=600):
        if path == "/search/album":
            return {"data": albums}
        if path == "/search":
            return {"data": search_tracks}
        if path == "/search/artist":
            return {"data": []}
        if path == "/artist/92/albums":
            return {"data": albums}
        if path == "/album/100":
            return {"id": 100, "title": "From Zero", "tracks": {"data": album_tracks}}
        raise AssertionError(f"неожиданный запрос к Deezer: {path}")

    monkeypatch.setattr(catalog, "deezer", fake_deezer)

    result = await catalog.search(db, "from zero", limit=25)

    titles = [track["title"] for track in result["tracks"]]
    assert titles[:11] == [f"Album track {i}" for i in range(1, 12)]
    assert titles[11] == "Check Ya", "остальная выдача должна идти после альбома"
    assert titles.count("Album track 1") == 1, "трек из альбома не должен дублироваться"
    assert result["tracks"][0]["track_no"] == 1
    assert result["tracks"][1]["track_no"] == 2

    family = [album for album in result["albums"] if album["artist"] == "Linkin Park"]
    assert family[0]["title"] == "From Zero"
    assert {album["title"] for album in family} == {
        "From Zero",
        "From Zero: A Cappellas + Instrumentals",
        "From Zero (Deluxe Edition)",
    }


@pytest.mark.anyio
async def test_search_does_not_expand_artist_name(tmp_path, monkeypatch):
    """Для «queen» альбомы не подменяются треклистом похожего названия."""
    db = tmp_path / "dmu.db"
    init_db(db)

    albums = [
        _raw_album(1, "Bohemian Rhapsody (The Original Soundtrack)", artist_id=51, artist="Queen"),
        _raw_album(2, "A Day At The Races", artist_id=51, artist="Queen"),
        _raw_album(3, "Queen Budapest", artist_id=51, artist="Queen"),
    ]
    tracks = [_raw_track(10, "Bohemian Rhapsody", "A Night At The Opera", 4, artist_id=51, artist="Queen")]

    async def fake_deezer(path, params, db_path, *, ttl=600):
        if path == "/search/album":
            return {"data": albums}
        if path == "/search":
            return {"data": tracks}
        if path == "/search/artist":
            return {"data": []}
        raise AssertionError(f"лишний запрос к Deezer: {path}")

    monkeypatch.setattr(catalog, "deezer", fake_deezer)

    result = await catalog.search(db, "queen", limit=25)

    assert [track["title"] for track in result["tracks"]] == ["Bohemian Rhapsody"]
    assert [album["title"] for album in result["albums"]] == [
        "Bohemian Rhapsody (The Original Soundtrack)",
        "A Day At The Races",
        "Queen Budapest",
    ]


def test_get_album_fills_whole_tracklist_from_deezer(client, monkeypatch):
    """Экран альбома показывает весь треклист, а не только треки из выдачи поиска."""
    settings = client.app.state.settings
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_92', 'Linkin Park')")
        conn.execute(
            "INSERT INTO albums(id, artist_id, name) VALUES('al_100', 'ar_92', 'From Zero')"
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title) "
            "VALUES('tr_1001', 'al_100', 'ar_92', 'Album track 1')"
        )

    detail_tracks = [
        _raw_track(1000 + i, f"Album track {i}", "From Zero", 100) for i in range(1, 12)
    ]

    async def fake_deezer(path, params, db_path, *, ttl=600):
        assert path == "/album/100"
        return {
            "id": 100,
            "title": "From Zero",
            "release_date": "2024-11-15",
            "cover_medium": "https://cdn/cover.jpg",
            "tracks": {"data": detail_tracks},
        }

    monkeypatch.setattr(catalog, "deezer", fake_deezer)

    body = client.get("/rest/getAlbum.view", params={**auth_params(), "id": "al_100"}).json()
    album = body["subsonic-response"]["album"]

    assert album["songCount"] == 11
    assert [song["title"] for song in album["song"]] == [
        f"Album track {i}" for i in range(1, 12)
    ]
    assert [song["track"] for song in album["song"]] == list(range(1, 12))
    assert album["year"] == 2024


def test_get_album_falls_back_to_local_when_deezer_down(client, monkeypatch):
    """Deezer лёг — альбом показывает то, что уже успело сохраниться."""
    settings = client.app.state.settings
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_92', 'Linkin Park')")
        conn.execute(
            "INSERT INTO albums(id, artist_id, name) VALUES('al_100', 'ar_92', 'From Zero')"
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title) "
            "VALUES('tr_1001', 'al_100', 'ar_92', 'Album track 1')"
        )

    async def boom(*args, **kwargs):
        raise catalog.CatalogError("deezer down")

    monkeypatch.setattr(catalog, "deezer", boom)

    body = client.get("/rest/getAlbum.view", params={**auth_params(), "id": "al_100"}).json()
    album = body["subsonic-response"]["album"]
    assert album["songCount"] == 1
    assert album["song"][0]["title"] == "Album track 1"
