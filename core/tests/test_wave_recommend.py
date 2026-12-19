"""Волна целиком: скип не сеет, дизлайк не возвращается, метки объясняют.

Здесь проверяется стык слоёв — журнал, профиль, чужая похожесть, порядок, —
а не каждая часть по отдельности. Сеть подменена на двух границах: Deezer и
ListenBrainz.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import catalog, genres, wave
from app.config import Settings
from app.db import connect
from app.main import create_app

USER = "tester"
PASSWORD = "secret-pass"

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def no_listenbrainz(monkeypatch):
    """По умолчанию в сеть не ходим: тесты про ListenBrainz подменяют сами."""

    async def empty(db_path, name, limit=5):
        return []

    monkeypatch.setattr(wave, "_similar_artists", empty)


@pytest.fixture(autouse=True)
def no_genre_background(monkeypatch):
    def fake_schedule(coro):
        coro.close()
        return None

    monkeypatch.setattr(genres, "_schedule", fake_schedule)


def seed_genre(ready, artist_id: int = 27, umbrella: str = "Rock & Alternative"):
    with connect(ready.db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO artist_genres(artist_id, genres, source, fetched_at) "
            "VALUES(?, ?, 'deezer', datetime('now'))",
            (
                str(artist_id),
                json.dumps(
                    {"leaves": ["Rock"], "umbrellas": [umbrella]}
                ),
            ),
        )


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
def ready(settings):
    TestClient(create_app(settings))
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_27', 'Daft Punk')")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_88', 'Kavinsky')")
        for index, artist in enumerate((27, 27, 88)):
            conn.execute(
                "INSERT INTO tracks(id, artist_id, title, duration) VALUES(?, ?, ?, 200)",
                (f"tr_{index}", f"ar_{artist}", f"Song {index}"),
            )
    return settings


def owner(settings) -> str:
    with connect(settings.db_path) as conn:
        return conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]


def raw_track(track_id: int, artist_id: int, artist: str, title: str) -> dict:
    return {
        "id": track_id,
        "title": title,
        "artist": {"id": artist_id, "name": artist},
        "album": {"id": 1, "title": "Album"},
        "duration": 200,
    }


def deezer_routes(routes: dict):
    async def fake(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        if path not in routes:
            raise catalog.CatalogError(f"Deezer unavailable: {path}")
        payload = routes[path]
        if isinstance(payload, Exception):
            raise payload
        return payload

    return fake


def add_listen(settings, track: str, seconds: int, completed: int) -> None:
    with connect(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO listens(user_id, track_id, seconds, completed, source) "
            "VALUES(?, ?, ?, ?, 'phone')",
            (owner(settings), track, seconds, completed),
        )


def add_like(settings, track: str) -> None:
    with connect(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO likes(user_id, track_id) VALUES(?, ?)", (owner(settings), track)
        )


async def test_skipped_track_does_not_seed_the_wave(settings, monkeypatch):
    """Пять секунд — это не прослушивание: семян нет, значит чарт."""
    TestClient(create_app(settings))
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_27', 'Band')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) VALUES('tr_1', 'ar_27', 'Skipped', 200)"
        )
    add_listen(settings, "tr_1", 5, 0)

    routes = {"/chart/0/tracks": {"data": [raw_track(10, 5, "Chart", "Hit")]}}
    monkeypatch.setattr(catalog, "deezer", deezer_routes(routes))

    result = await wave.wave_for_user(settings.db_path, owner(settings), 3)

    assert result["seed"]["mode"] == "chart"
    assert result["seed"]["artists"] == []


async def test_finished_track_builds_genre_profile(ready, monkeypatch):
    add_listen(ready, "tr_1", 200, 1)
    seed_genre(ready)

    routes = {
        "/chart/152/tracks": {"data": [raw_track(1, 27, "Daft Punk", "Aerodynamic")]},
        "/artist/27/top": {"data": []},
        "/artist/27/related": {"data": []},
        "/chart/0/tracks": {"data": []},
    }
    monkeypatch.setattr(catalog, "deezer", deezer_routes(routes))

    result = await wave.wave_for_user(ready.db_path, owner(ready), 3)

    assert result["seed"]["mode"] == "history"
    assert result["seed"]["tags"] == ["Rock & Alternative"]
    assert [item["id"] for item in result["tracks"]] == ["1"]


async def test_disliked_track_never_returns(ready, monkeypatch):
    add_listen(ready, "tr_1", 200, 1)
    seed_genre(ready)
    with connect(ready.db_path) as conn:
        conn.execute(
            "INSERT INTO dislikes(user_id, track_id) VALUES(?, 'tr_0')", (owner(ready),)
        )

    routes = {
        "/chart/152/tracks": {
            "data": [
                raw_track(0, 27, "Daft Punk", "One More Time"),
                raw_track(1, 27, "Daft Punk", "Aerodynamic"),
            ]
        },
        "/artist/27/top": {"data": []},
        "/artist/27/related": {"data": []},
        "/chart/0/tracks": {"data": []},
    }
    monkeypatch.setattr(catalog, "deezer", deezer_routes(routes))

    result = await wave.wave_for_user(ready.db_path, owner(ready), 5)

    ids = [item["id"] for item in result["tracks"]]
    assert "0" not in ids
    assert "1" in ids


async def test_wave_explains_itself_with_genre_tags(ready, monkeypatch):
    add_listen(ready, "tr_1", 200, 1)
    seed_genre(ready)

    routes = {
        "/chart/152/tracks": {"data": [raw_track(1, 27, "Daft Punk", "Aerodynamic")]},
        "/artist/27/top": {"data": []},
        "/artist/27/related": {"data": []},
        "/chart/0/tracks": {"data": []},
    }
    monkeypatch.setattr(catalog, "deezer", deezer_routes(routes))

    result = await wave.wave_for_user(ready.db_path, owner(ready), 3)

    assert result["seed"]["tags"] == ["Rock & Alternative"]


async def test_listenbrainz_neighbours_become_candidates(ready, monkeypatch):
    add_listen(ready, "tr_1", 200, 1)
    seed_genre(ready, 27)
    seed_genre(ready, 88)

    async def similar(db_path, name, limit=5):
        return [{"id": "mbid", "name": "Kavinsky", "score": 900}]

    monkeypatch.setattr(wave, "_similar_artists", similar)
    routes = {
        "/search/artist": {"data": [{"id": 88, "name": "Kavinsky"}]},
        "/chart/152/tracks": {"data": []},
        "/artist/27/top": {"data": [raw_track(1, 27, "Daft Punk", "Aerodynamic")]},
        "/artist/27/related": {"data": []},
        "/artist/27/albums": {"data": []},
        "/artist/88/top": {"data": [raw_track(2, 88, "Kavinsky", "Nightcall")]},
        "/chart/0/tracks": {"data": []},
    }
    monkeypatch.setattr(catalog, "deezer", deezer_routes(routes))

    result = await wave.wave_for_user(ready.db_path, owner(ready), 5)

    artists = {item["artist"] for item in result["tracks"]}
    assert artists == {"Daft Punk", "Kavinsky"}


async def test_chart_is_bounded_as_exploration(ready, monkeypatch):
    """Чарт — только доля исследования и никогда не добивает ядро."""
    add_listen(ready, "tr_1", 200, 1)
    seed_genre(ready)

    routes = {
        "/chart/152/tracks": {
            "data": [
                raw_track(1, 27, "Daft Punk", "Aerodynamic"),
                raw_track(2, 27, "Daft Punk", "Digital Love"),
            ]
        },
        "/artist/27/top": {"data": []},
        "/artist/27/related": {"data": []},
        "/chart/0/tracks": {"data": [raw_track(10, 5, "Chart", "Hit")]},
    }
    monkeypatch.setattr(catalog, "deezer", deezer_routes(routes))

    result = await wave.wave_for_user(ready.db_path, owner(ready), 5)

    ids = [item["id"] for item in result["tracks"]]
    assert "1" in ids and "2" in ids and "10" in ids
    chart_tracks = [item for item in result["tracks"] if item.get("origin") == "chart"]
    assert len(chart_tracks) == 1, "чужим треком ядро не добивается"


def test_endpoint_sends_the_explanation_to_the_client(ready, monkeypatch):
    """`seed` обязан доехать до клиента: иначе строка объяснения не появится."""
    add_listen(ready, "tr_1", 200, 1)
    seed_genre(ready)

    routes = {
        "/chart/152/tracks": {"data": [raw_track(1, 27, "Daft Punk", "Aerodynamic")]},
        "/artist/27/top": {"data": []},
        "/artist/27/related": {"data": []},
        "/chart/0/tracks": {"data": []},
    }
    monkeypatch.setattr(catalog, "deezer", deezer_routes(routes))

    client = TestClient(create_app(ready))
    body = client.get(
        "/rest/wave",
        params={"u": USER, "p": PASSWORD, "v": "1.16.1", "c": "test", "f": "json", "count": 3},
    ).json()["subsonic-response"]

    wave_body = body["wave"]
    assert wave_body["seed"]["mode"] == "history"
    assert wave_body["seed"]["tags"] == ["Rock & Alternative"]
    assert wave_body["song"][0]["id"] == "tr_1"


async def test_similar_name_mismatch_is_not_substituted(ready, monkeypatch):
    """Два разных «Кино» — чужая музыка. Не угадываем по первому результату."""
    add_listen(ready, "tr_1", 200, 1)
    seed_genre(ready)

    async def similar(db_path, name, limit=5):
        return [{"id": "mbid", "name": "Kavinsky", "score": 900}]

    monkeypatch.setattr(wave, "_similar_artists", similar)
    routes = {
        "/search/artist": {"data": [{"id": 88, "name": "Kavinsky Tribute Band"}]},
        "/artist/27/top": {"data": [raw_track(1, 27, "Daft Punk", "Aerodynamic")]},
        "/artist/27/related": {"data": []},
        "/chart/0/tracks": {"data": []},
    }
    monkeypatch.setattr(catalog, "deezer", deezer_routes(routes))

    result = await wave.wave_for_user(ready.db_path, owner(ready), 5)

    assert {item["artist"] for item in result["tracks"]} == {"Daft Punk"}
