"""Год выпуска трека: карточки каталога, «О треке» и ленивый запрос в Deezer."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import catalog, wave
from app.config import Settings
from app.db import connect, init_db
from app.main import create_app
from app.tracks import TrackCard, ensure_track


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
def client(settings) -> TestClient:
    return TestClient(create_app(settings))


def auth() -> dict:
    return {"u": "tester", "p": "secret", "v": "1.15.0", "c": "test", "f": "json"}


def seed_track(db, track_id: str = "100", *, year: int | None = None) -> None:
    with connect(db) as conn:
        ensure_track(
            conn,
            TrackCard(
                id=track_id,
                title="Song",
                artist="Artist",
                artist_id="7",
                album="Album",
                album_id="70",
                duration=200,
                year=year,
            ),
        )


def test_track_item_reads_year_from_release_date_and_album():
    direct = catalog.track_item(
        {
            "id": 1,
            "title": "Old Song",
            "release_date": "1994-03-01",
            "artist": {"id": 5, "name": "Band"},
            "album": {"id": 6, "title": "Record"},
        }
    )
    assert direct["year"] == 1994
    nested = catalog.track_item(
        {
            "id": 2,
            "title": "Newer",
            "artist": {"id": 5, "name": "Band"},
            "album": {"id": 7, "title": "Later", "release_date": "2022-08-05"},
        }
    )
    assert nested["year"] == 2022
    # Выдача поиска/чарта даты не несёт — год честно пустой.
    none = catalog.track_item({"id": 3, "title": "Unknown", "artist": {"id": 5, "name": "Band"}})
    assert none["year"] is None


@pytest.mark.anyio
async def test_album_tracks_carry_release_year(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)

    async def fake(path, params, db_path, *, ttl=600):
        assert path == "/album/910/tracks"
        return {
            "data": [
                {
                    "id": 1,
                    "title": "Track",
                    "duration": 200,
                    "artist": {"id": 7, "name": "Artist"},
                    "explicit_lyrics": False,
                }
            ]
        }

    monkeypatch.setattr(catalog, "deezer", fake)
    raw = await wave._album_tracks(db, {"id": 910, "title": "Alb", "release_date": "2020-02-02"})
    cards = wave._tracks(raw, "new")
    assert cards[0]["year"] == 2020


def test_to_song_carries_year_from_card_or_catalog_map():
    from_card = wave.to_song(
        {"id": 5, "title": "T", "artist": "A", "album_id": "9", "artist_id": "1", "year": 2001}
    )
    assert from_card["year"] == 2001
    from_map = wave.to_song(
        {"id": 5, "title": "T", "artist": "A", "album_id": "9", "artist_id": "1"},
        year=1984,
    )
    assert from_map["year"] == 1984


def test_track_info_returns_db_year_without_network(client, settings, monkeypatch):
    seed_track(settings.db_path, year=1994)
    calls: list[str] = []

    async def fake(path, params, db_path, *, ttl=600):
        calls.append(path)
        raise catalog.CatalogError("should not be called")

    monkeypatch.setattr(catalog, "deezer", fake)
    body = client.get("/api/track/tr_100/info", params=auth()).json()
    assert body == {"status": "ok", "track_id": "tr_100", "year": 1994}
    assert calls == []


def test_track_info_fetches_year_once_and_saves_it(client, settings, monkeypatch):
    seed_track(settings.db_path, year=None)
    calls: list[str] = []

    async def fake(path, params, db_path, *, ttl=600):
        calls.append(path)
        assert path == "/track/100"
        return {"id": 100, "release_date": "2022-08-05"}

    monkeypatch.setattr(catalog, "deezer", fake)
    body = client.get("/api/track/tr_100/info", params=auth()).json()
    assert body == {"status": "ok", "track_id": "tr_100", "year": 2022}
    assert calls == ["/track/100"]
    # Год записан в каталог: второй заход уже без сети и виден в Subsonic-песне.
    again = client.get("/api/track/tr_100/info", params=auth()).json()
    assert again["year"] == 2022
    assert calls == ["/track/100"]
    song = client.get("/rest/getSong.view", params={**auth(), "id": "tr_100"}).json()
    assert song["subsonic-response"]["song"]["year"] == 2022
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT year FROM albums WHERE id = 'al_70'").fetchone()["year"] == 2022


def test_track_info_does_not_fail_when_deezer_down(client, settings, monkeypatch):
    seed_track(settings.db_path, year=None)

    async def boom(path, params, db_path, *, ttl=600):
        raise catalog.CatalogError("Deezer unavailable: boom")

    monkeypatch.setattr(catalog, "deezer", boom)
    body = client.get("/api/track/tr_100/info", params=auth()).json()
    assert body == {"status": "ok", "track_id": "tr_100", "year": None}


def test_track_info_unknown_track_is_failed(client):
    body = client.get("/api/track/tr_999999/info", params=auth()).json()
    assert body["status"] == "failed"


def test_song_falls_back_to_album_year_when_track_year_empty(client, settings):
    seed_track(settings.db_path, year=2001)
    with connect(settings.db_path) as conn:
        conn.execute("UPDATE tracks SET year = NULL WHERE id = 'tr_100'")
    song = client.get("/rest/getSong.view", params={**auth(), "id": "tr_100"}).json()
    assert song["subsonic-response"]["song"]["year"] == 2001
