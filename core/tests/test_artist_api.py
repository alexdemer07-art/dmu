"""Экран артиста: полная дискография Deezer, топ, похожие и дозавод альбома."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import catalog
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


def raw_track(track_id: int, artist_id: int, artist: str, title: str, album_id: int, album: str) -> dict:
    return {
        "id": track_id,
        "title": title,
        "title_short": title,
        "duration": 200,
        "explicit_lyrics": False,
        "preview": None,
        "artist": {"id": artist_id, "name": artist},
        "album": {"id": album_id, "title": album},
    }


def fake_deezer(routes: dict):
    async def deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        if path not in routes:
            raise catalog.CatalogError(f"Deezer unavailable: {path}")
        payload = routes[path]
        if isinstance(payload, Exception):
            raise payload
        return payload

    return deezer


def acdc_routes() -> dict:
    return {
        "/artist/27": {"id": 27, "name": "AC/DC", "picture_medium": "http://pic/27"},
        "/artist/27/albums": {
            "data": [
                {"id": 100, "title": "Highway To Hell", "release_date": "1979-07-27", "nb_tracks": 10, "cover_medium": "http://c/100"},
                {"id": 200, "title": "Back In Black", "release_date": "1980-07-25", "nb_tracks": 10, "cover_medium": "http://c/200"},
            ]
        },
        "/artist/27/top": {
            "data": [
                raw_track(301, 27, "AC/DC", "Highway to Hell", 100, "Highway To Hell"),
                raw_track(302, 27, "AC/DC", "Back in Black", 200, "Back In Black"),
            ]
        },
        "/artist/27/related": {
            "data": [
                {"id": 99, "name": "Led Zeppelin", "picture_medium": "http://pic/99"},
            ]
        },
    }


async def test_wave_picture_only_requests_artist_metadata(client, monkeypatch):
    calls = []

    async def lookup(path, params, db_path, *, ttl):
        calls.append(path)
        if path == "/artist/404":
            raise catalog.CatalogError("offline")
        return {"picture_big": "https://pic/big", "picture_medium": "https://pic/small"}

    monkeypatch.setattr(catalog, "deezer", lookup)
    assert client.get("/api/artist/ar_27/picture", params=auth()).json() == {
        "picture": "https://pic/big"
    }
    for artist_id in ("404", "unknown"):
        assert client.get(f"/api/artist/{artist_id}/picture", params=auth()).json() == {
            "picture": None
        }
    assert calls == ["/artist/27", "/artist/404"]


async def test_artist_page_returns_full_discography_top_and_similar(client, db, monkeypatch):
    monkeypatch.setattr(catalog, "deezer", fake_deezer(acdc_routes()))

    body = client.get("/api/artist/ar_27", params=auth()).json()
    assert body["status"] == "ok"
    assert body["artist"]["id"] == "ar_27"
    assert body["artist"]["name"] == "AC/DC"
    assert body["artist"]["artistImageUrl"] == "http://pic/27"
    # Вся дискография: 2 альбома (а не «1 локальный»), новые релизы первыми.
    assert [a["name"] for a in body["albums"]] == ["Back In Black", "Highway To Hell"]
    assert [a["id"] for a in body["albums"]] == ["al_200", "al_100"]
    assert body["artist"]["albumCount"] == 2
    # Топ — треки в Subsonic-форме, заведены в каталог.
    assert [s["id"] for s in body["top"]] == ["tr_301", "tr_302"]
    assert body["top"][0]["artistId"] == "ar_27"
    # Похожие — карточки артистов.
    assert body["similar"][0]["id"] == "ar_99"
    assert body["similar"][0]["name"] == "Led Zeppelin"

    with connect(db) as conn:
        album_ids = {row["id"] for row in conn.execute("SELECT id FROM albums")}
        track_ids = {row["id"] for row in conn.execute("SELECT id FROM tracks")}
    assert {"al_100", "al_200"} <= album_ids
    assert {"tr_301", "tr_302"} <= track_ids


async def test_artist_page_falls_back_to_local_albums_when_deezer_is_down(client, db, monkeypatch):
    with connect(db) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_27', 'AC/DC')")
        conn.execute(
            "INSERT INTO albums(id, artist_id, name, year) VALUES('al_100', 'ar_27', 'Highway To Hell', 1979)"
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES('tr_301', 'al_100', 'ar_27', 'Highway to Hell', 200)"
        )
    monkeypatch.setattr(catalog, "deezer", fake_deezer({}))

    body = client.get("/api/artist/ar_27", params=auth()).json()
    assert body["status"] == "ok"
    assert body["artist"]["name"] == "AC/DC"
    assert [a["id"] for a in body["albums"]] == ["al_100"]
    assert body["top"] == []
    assert body["similar"] == []


async def test_artist_page_resolves_empty_cyrillic_stub_to_latin_discography(client, db, monkeypatch):
    """Пустой дубль «Сектор Газа» (6459787) ведёт на Sektor Gaza (3083691) с альбомами."""
    routes = {
        "/artist/6459787": {"id": 6459787, "name": "Сектор Газа", "picture_medium": "http://pic/stub"},
        "/artist/6459787/albums": {"data": []},
        "/artist/6459787/top": {"data": []},
        "/artist/6459787/related": {"data": []},
        "/artist/3083691": {"id": 3083691, "name": "Sektor Gaza", "picture_medium": "http://pic/real"},
        "/artist/3083691/albums": {
            "data": [
                {
                    "id": 6719163,
                    "title": "Nazhmi Na Gaz",
                    "release_date": "2013-02-25",
                    "nb_tracks": 14,
                    "cover_medium": "http://c/1",
                }
            ]
        },
        "/artist/3083691/top": {
            "data": [raw_track(68608632, 3083691, "Sektor Gaza", "Kolkhoznyy Pank", 6719163, "Kolkhoznyy Pank")]
        },
        "/artist/3083691/related": {"data": []},
    }
    real = routes["/artist/3083691"]
    real_search = {"id": 3083691, "name": "Sektor Gaza", "nb_album": 16, "nb_fan": 122378}

    async def fake(path, params, db_path, *, ttl=600):
        if path == "/search/artist":
            if params["q"] in ("Сектор Газа", "sektor gaza"):
                return {"data": [real_search]}
            return {"data": []}
        if path not in routes:
            raise catalog.CatalogError(f"Deezer unavailable: {path}")
        return routes[path]

    monkeypatch.setattr(catalog, "deezer", fake)

    body = client.get("/api/artist/ar_6459787", params=auth()).json()

    assert body["status"] == "ok"
    assert body["artist"]["id"] == "ar_3083691"
    assert body["artist"]["name"] == "Sektor Gaza"
    assert body["artist"]["albumCount"] == 1
    assert [a["id"] for a in body["albums"]] == ["al_6719163"]
    assert [s["id"] for s in body["top"]] == ["tr_68608632"]
    with connect(db) as conn:
        rows = conn.execute(
            "SELECT id, name FROM artists WHERE id IN ('ar_6459787', 'ar_3083691') ORDER BY id"
        ).fetchall()
    assert [(row["id"], row["name"]) for row in rows] == [("ar_3083691", "Sektor Gaza")]


async def test_artist_page_keeps_empty_artist_without_same_name_alias(client, monkeypatch):
    routes = {
        "/artist/6459787": {"id": 6459787, "name": "Сектор Газа", "picture_medium": "http://pic/stub"},
        "/artist/6459787/albums": {"data": []},
        "/artist/6459787/top": {"data": []},
        "/artist/6459787/related": {"data": []},
    }

    async def fake(path, params, db_path, *, ttl=600):
        if path == "/search/artist":
            # Похожее имя, но не тот же артист — подменять нельзя.
            return {"data": [{"id": 4615538, "name": "Сектор Газовой Атаки", "nb_album": 46, "nb_fan": 592}]}
        if path not in routes:
            raise catalog.CatalogError(f"Deezer unavailable: {path}")
        return routes[path]

    monkeypatch.setattr(catalog, "deezer", fake)

    body = client.get("/api/artist/ar_6459787", params=auth()).json()
    assert body["status"] == "ok"
    assert body["artist"]["id"] == "ar_6459787"
    assert body["albums"] == []


async def test_artist_page_unknown_artist_is_error(client, monkeypatch):
    monkeypatch.setattr(catalog, "deezer", fake_deezer({}))
    body = client.get("/api/artist/ar_404", params=auth()).json()
    assert body["status"] == "failed"


async def test_get_album_auto_creates_missing_deezer_album(client, db, monkeypatch):
    routes = {
        "/album/555": {
            "id": 555,
            "title": "Fresh Discography Album",
            "release_date": "2024-05-01",
            "cover_medium": "http://c/555",
            "artist": {"id": 27, "name": "AC/DC"},
            "tracks": {
                "data": [
                    raw_track(701, 27, "AC/DC", "First", 555, "Fresh Discography Album"),
                    raw_track(702, 27, "AC/DC", "Second", 555, "Fresh Discography Album"),
                ]
            },
        }
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    body = client.get("/rest/getAlbum", params={**auth(), "id": "al_555"}).json()
    assert body["subsonic-response"]["status"] == "ok"
    album = body["subsonic-response"]["album"]
    assert album["name"] == "Fresh Discography Album"
    assert album["artist"] == "AC/DC"
    assert [s["title"] for s in album["song"]] == ["First", "Second"]
    with connect(db) as conn:
        assert conn.execute("SELECT 1 FROM albums WHERE id = 'al_555'").fetchone()
        assert conn.execute("SELECT 1 FROM tracks WHERE id = 'tr_701'").fetchone()
