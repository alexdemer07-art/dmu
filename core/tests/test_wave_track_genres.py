"""Per-track жанры в персональной волне и серверный флаг `track_genres`."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import catalog, genres, track_genres, wave
from app.config import Settings
from app.db import connect
from app.main import create_app

USER = "tester"
PASSWORD = "secret"
OWNER = "u_owner"
ROCK = "Rock & Alternative"
HIPHOP = "Hip-Hop & R&B"

pytestmark = pytest.mark.anyio

ALL_CHART_GENRES = (132, 116, 152, 113, 165, 85, 106, 466, 144, 129, 98, 464, 169, 197, 153)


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


def chart_routes(by_genre: dict) -> dict:
    routes: dict = {}
    for genre_id in ALL_CHART_GENRES:
        routes[f"/chart/{genre_id}/tracks"] = {"data": by_genre.get(genre_id, [])}
    routes["/chart/0/tracks"] = {"data": []}
    return routes


def empty_artist_routes(artist_ids) -> dict:
    routes: dict = {}
    for artist_id in artist_ids:
        routes[f"/artist/{artist_id}/top"] = {"data": []}
        routes[f"/artist/{artist_id}/related"] = {"data": []}
        routes[f"/artist/{artist_id}/albums"] = {"data": []}
    return routes


def fake_deezer(routes: dict):
    async def deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        if path not in routes:
            raise catalog.CatalogError(f"Deezer unavailable: {path}")
        payload = routes[path]
        if isinstance(payload, Exception):
            raise payload
        return payload

    return deezer


def seed_artist_genre(db, artist_id: int, umbrellas: list[str], leaves=()):
    with connect(db) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO artist_genres(artist_id, genres, source, fetched_at) "
            "VALUES(?, ?, 'deezer', datetime('now'))",
            (str(artist_id), json.dumps({"leaves": list(leaves), "umbrellas": umbrellas})),
        )


def seed_like(db, *, with_track_evidence: bool = True):
    with connect(db) as conn:
        conn.execute("INSERT OR IGNORE INTO artists(id, name) VALUES('ar_1', 'Artist 1')")
        conn.execute(
            "INSERT OR IGNORE INTO albums(id, artist_id, name) VALUES('al_1', 'ar_1', 'Album 1')"
        )
        conn.execute(
            "INSERT OR IGNORE INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES('tr_1', 'al_1', 'ar_1', 'Fav', 200)"
        )
        conn.execute(
            "INSERT OR IGNORE INTO likes(user_id, track_id) VALUES(?, 'tr_1')", (OWNER,)
        )
    seed_artist_genre(db, 1, [ROCK], ["Rock"])
    if with_track_evidence:
        track_genres.save_evidence(
            db, "tr_1", "youtube", {"id": "vid1", "title": "Fav", "tags": ["phonk"]}
        )


def owner_id(db) -> str:
    with connect(db) as conn:
        return conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]


async def test_personal_wave_uses_per_track_taste_and_flag_switches_old_path(
    client, db, monkeypatch
):
    seed_like(db)
    routes = chart_routes({})
    routes.update(empty_artist_routes(range(1, 5)))
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    new = await wave.wave_for_user(db, owner_id(db), 5, track_genres=True)
    old = await wave.wave_for_user(db, owner_id(db), 5, track_genres=False)

    assert new["seed"]["mode"] == "history"
    assert new["seed"]["tags"] == [HIPHOP]
    assert old["seed"]["mode"] == "history"
    assert old["seed"]["tags"] == [ROCK]

    # Флаг доезжает через оба HTTP-маршрута.
    rest_new = client.get(
        "/rest/wave", params={**auth(), "count": 5, "track_genres": 1}
    ).json()["subsonic-response"]["wave"]
    rest_old = client.get(
        "/rest/wave", params={**auth(), "count": 5, "track_genres": 0}
    ).json()["subsonic-response"]["wave"]
    api_old = client.get(
        "/api/wave", params={**auth(), "limit": 5, "track_genres": 0}
    ).json()
    assert rest_new["seed"]["tags"] == [HIPHOP]
    assert rest_old["seed"]["tags"] == [ROCK]
    assert api_old["seed"]["tags"] == [ROCK]


async def test_per_track_genres_override_candidates_and_enqueue_missing(
    client, db, monkeypatch
):
    seed_like(db)
    # Чужой per-track жанр у кандидата переопределяет artist-зонтик чарта.
    track_genres.save_evidence(db, "tr_501", "deezer", {"genres": ["Rock"]})
    chart = [
        raw_track(500, 50, "Core Artist", "Core Song"),
        raw_track(501, 51, "Alien Artist", "Alien Song"),
    ]
    routes = chart_routes({116: chart})
    routes.update(empty_artist_routes(range(1, 60)))
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(db, owner_id(db), 10, track_genres=True)
    found = {str(item["id"]): item for item in result["tracks"]}
    assert "500" in found
    assert found["500"]["umbrellas"] == [HIPHOP]
    if "501" in found:
        assert found["501"]["umbrellas"] == [ROCK], "per-track жанр главнее чарта"
    assert found.get("501", {}).get("umbrellas", [ROCK]) == [ROCK]

    with connect(db) as conn:
        queued = {
            row["track_id"]
            for row in conn.execute("SELECT track_id FROM track_enrich_queue").fetchall()
        }
    assert "tr_500" in queued, "кандидат без своих жанров уходит в фоновую очередь"
    assert "tr_501" not in queued, "у трека уже есть свои жанры"


def test_enqueue_missing_genres_caps_pool_and_keeps_selected_first(db):
    """Пул большой, а очередь обогащения не должна разрастаться на тысячи:
    выбранные треки попадают первыми, хвост обрезается лимитом."""
    pool = [{"id": str(10000 + i), "title": f"Song {i}", "artist": f"Artist {i}"} for i in range(200)]
    selected = [{"id": "99999", "title": "Picked", "artist": "Artist"}]
    wave._enqueue_missing_genres(db, pool, selected=selected, limit=25)
    with connect(db) as conn:
        rows = conn.execute(
            "SELECT track_id, priority FROM track_enrich_queue"
        ).fetchall()
    assert len(rows) == 25
    queued = {row["track_id"]: row["priority"] for row in rows}
    assert queued["tr_99999"] == 1
    assert all(priority == 0 for track_id, priority in queued.items() if track_id != "tr_99999")
