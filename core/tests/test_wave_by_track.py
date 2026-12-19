"""«Волна по треку»: явный сид-трек, свой район и ошибка 70 на неизвестный id."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import catalog, genres, wave
from app.config import Settings
from app.db import connect
from app.main import create_app

USER = "tester"
PASSWORD = "secret"
ROCK = "Rock & Alternative"

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def no_listenbrainz(monkeypatch):
    async def empty(db_path, name, limit=5):
        return []

    monkeypatch.setattr(wave, "_similar_artists", empty)


@pytest.fixture(autouse=True)
def no_background(monkeypatch):
    def fake_schedule(coro):
        coro.close()
        return None

    monkeypatch.setattr(genres, "_schedule", fake_schedule)


@pytest.fixture()
def settings(tmp_path, secret_key) -> Settings:
    return Settings(
        db_path=tmp_path / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )


@pytest.fixture()
def client(settings) -> TestClient:
    return TestClient(create_app(settings))


@pytest.fixture()
def db(client, settings):
    return settings.db_path


def auth() -> dict:
    return {"u": USER, "p": PASSWORD, "v": "1.15.0", "c": "test", "f": "json"}


def owner_id(db) -> str:
    with connect(db) as conn:
        return conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]


def raw_track(track_id: int, artist_id: int, artist: str, title: str) -> dict:
    return {
        "id": track_id,
        "title": title,
        "title_short": title,
        "title_version": "",
        "duration": 200,
        "explicit_lyrics": False,
        "preview": None,
        "rank": 1000,
        "artist": {"id": artist_id, "name": artist},
        "album": {"id": track_id * 10, "title": f"Album {track_id}"},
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


def seed_library_track(db, track_id: int = 555) -> None:
    with connect(db) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_27', 'Daft Punk')")
        conn.execute(
            "INSERT INTO albums(id, artist_id, name) VALUES('al_27', 'ar_27', 'Discovery')"
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES(?, 'al_27', 'ar_27', 'Seed Song', 200)",
            (f"tr_{track_id}",),
        )
        conn.execute(
            "INSERT INTO artist_genres(artist_id, genres, source, fetched_at) "
            "VALUES('27', ?, 'deezer', datetime('now'))",
            (json.dumps({"leaves": ["Rock"], "umbrellas": [ROCK]}),),
        )


async def test_seed_track_from_db_builds_artist_radio_and_excludes_seed(to_db, monkeypatch):
    db = to_db
    routes = {
        "/artist/27/top": {
            "data": [
                raw_track(555, 27, "Daft Punk", "Seed Song"),
                raw_track(1, 27, "Daft Punk", "Aerodynamic"),
                raw_track(2, 27, "Daft Punk", "Digital Love"),
            ]
        },
        "/artist/27/related": {"data": [{"id": 88, "name": "Kavinsky"}]},
        "/artist/88/top": {"data": [raw_track(3, 88, "Kavinsky", "Nightcall")]},
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(db, owner_id(db), 10, seed_track="tr_555")

    assert result["seed"]["mode"] == "track"
    assert result["seed"]["artists"] == [
        {"id": "27", "name": "Daft Punk", "from": "track"}
    ]
    assert result["seed"]["tags"] == [ROCK]
    ids = {item["id"] for item in result["tracks"]}
    assert "555" not in ids, "сам сид-трек в волну не попадает"
    assert {"1", "2", "3"} <= ids
    assert {item["artist"] for item in result["tracks"]} == {"Daft Punk", "Kavinsky"}

    # Продолжение с тем же seed_track и exclude остаётся в том же районе.
    again = await wave.wave_for_user(
        db,
        owner_id(db),
        10,
        seed_track="555",
        exclude_ids={"1", "tr_3"},
    )
    again_ids = {item["id"] for item in again["tracks"]}
    assert "1" not in again_ids and "3" not in again_ids
    assert "2" in again_ids
    assert {item["artist"] for item in again["tracks"]} <= {"Daft Punk", "Kavinsky"}


async def test_seed_track_not_in_db_is_fetched_from_deezer(client, db, monkeypatch):
    routes = {
        "/track/777": {
            "id": 777,
            "title": "Deezer Seed",
            "title_short": "Deezer Seed",
            "duration": 200,
            "explicit_lyrics": False,
            "preview": None,
            "artist": {"id": 55, "name": "Band X"},
            "album": {"id": 5, "title": "Album X"},
        },
        "/artist/55/top": {"data": [raw_track(888, 55, "Band X", "Next Song")]},
        "/artist/55/related": {"data": []},
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    body = client.get(
        "/api/wave",
        params={**auth(), "limit": 5, "seed_track": "777"},
    ).json()

    assert body["seed"]["mode"] == "track"
    assert body["seed"]["artists"] == [
        {"id": "55", "name": "Band X", "from": "track"}
    ]
    ids = {track["id"] for track in body["tracks"]}
    assert "777" not in ids
    assert "888" in ids

    rest = client.get(
        "/rest/wave",
        params={**auth(), "count": 5, "seed_track": "tr_777"},
    ).json()["subsonic-response"]["wave"]
    assert rest["seed"]["mode"] == "track"
    assert [song["id"] for song in rest["song"]] == ["tr_888"]


async def test_unknown_seed_track_returns_subsonic_error_70(client, monkeypatch):
    monkeypatch.setattr(catalog, "deezer", fake_deezer({}))

    rest = client.get(
        "/rest/wave",
        params={**auth(), "seed_track": "tr_404"},
    )
    rest_body = rest.json()["subsonic-response"]
    assert rest.status_code == 200
    assert rest_body["status"] == "failed"
    assert rest_body["error"]["code"] == 70

    api = client.get(
        "/api/wave",
        params={**auth(), "seed_track": "tr_404"},
    )
    api_body = api.json()["subsonic-response"]
    assert api_body["status"] == "failed"
    assert api_body["error"]["code"] == 70

    # Нечисловой id — тоже «трек не найден», а не пустая волна.
    bad = client.get(
        "/rest/wave",
        params={**auth(), "seed_track": "not-a-track"},
    ).json()["subsonic-response"]
    assert bad["error"]["code"] == 70


@pytest.fixture()
def to_db(client, db):
    seed_library_track(db)
    return db
