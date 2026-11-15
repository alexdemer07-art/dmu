"""Каталог: нормализация ответов Deezer и кэш. Без сети — фикстуры вместо HTTP."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import catalog
from app.config import Settings
from app.db import init_db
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
