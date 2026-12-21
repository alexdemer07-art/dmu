"""Явные волны по жанру и поджанру: только выбранный уровень и честная пустота."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import catalog, discovery, genres, track_genres, wave
from app.config import Settings
from app.db import connect
from app.main import create_app

USER = "tester"
PASSWORD = "secret"
OWNER = "u_owner"
ROCK = "Rock & Alternative"
ELECTRONIC = "Electronic"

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
    monkeypatch.setattr(discovery, "schedule_warm_tag", lambda *args, **kwargs: None)
    monkeypatch.setattr(discovery, "schedule_warm_track", lambda *args, **kwargs: None)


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


def raw_track(track_id: int, artist_id: int, artist: str, title: str | None = None) -> dict:
    text = title or f"Track {track_id}"
    return {
        "id": track_id,
        "title": text,
        "title_short": text,
        "title_version": "",
        "duration": 200,
        "explicit_lyrics": False,
        "preview": None,
        "rank": 1000,
        "artist": {"id": artist_id, "name": artist},
        "album": {"id": track_id * 10, "title": f"Album {track_id}"},
    }


def chart_routes(by_genre: dict, explore=None) -> dict:
    routes: dict = {}
    for genre_id in ALL_CHART_GENRES:
        payload = by_genre.get(genre_id, [])
        routes[f"/chart/{genre_id}/tracks"] = payload if callable(payload) else {"data": payload}
    routes["/chart/0/tracks"] = explore if callable(explore) else {"data": explore or []}
    return routes


def empty_artist_routes(artist_ids) -> dict:
    routes: dict = {}
    for artist_id in artist_ids:
        routes[f"/artist/{artist_id}/top"] = {"data": []}
        routes[f"/artist/{artist_id}/related"] = {"data": []}
        routes[f"/artist/{artist_id}/albums"] = {"data": []}
    return routes


def fake_deezer(routes: dict, calls: list | None = None):
    async def deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        if calls is not None:
            calls.append((path, dict(params or {})))
        if path not in routes:
            raise catalog.CatalogError(f"Deezer unavailable: {path}")
        payload = routes[path]
        if callable(payload):
            payload = payload(params or {})
        if isinstance(payload, Exception):
            raise payload
        return payload

    return deezer


def owner_id(db) -> str:
    with connect(db) as conn:
        return conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]


def add_track(db, track_id: int, artist_id: int, artist: str, title: str | None = None):
    with connect(db) as conn:
        conn.execute("INSERT OR IGNORE INTO artists(id, name) VALUES(?, ?)", (f"ar_{artist_id}", artist))
        conn.execute(
            "INSERT OR IGNORE INTO albums(id, artist_id, name) VALUES(?, ?, ?)",
            (f"al_{artist_id}", f"ar_{artist_id}", f"Album {artist_id}"),
        )
        conn.execute(
            "INSERT OR IGNORE INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES(?, ?, ?, ?, 200)",
            (f"tr_{track_id}", f"al_{artist_id}", f"ar_{artist_id}", title or f"Track {track_id}"),
        )


def seed_genre(db, artist_id: int, umbrellas: list[str], leaves=()):
    with connect(db) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO artist_genres(artist_id, genres, source, fetched_at) "
            "VALUES(?, ?, 'deezer', datetime('now'))",
            (str(artist_id), json.dumps({"leaves": list(leaves), "umbrellas": umbrellas})),
        )


def like(db, track_id: int, artist_id: int, artist: str, title: str):
    add_track(db, track_id, artist_id, artist, title)
    with connect(db) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO likes(user_id, track_id) VALUES(?, ?)",
            (OWNER, f"tr_{track_id}"),
        )


def listen(db, track_id: int, artist_id: int, artist: str, title: str, days_ago: int = 2):
    add_track(db, track_id, artist_id, artist, title)
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO listens(user_id, track_id, played_at, seconds, completed, source) "
            "VALUES(?, ?, datetime('now', ?), 200, 1, 'phone')",
            (OWNER, f"tr_{track_id}", f"-{days_ago} days"),
        )


async def test_explicit_genre_wave_only_selected_umbrella_and_filters(client, db, monkeypatch):
    like(db, 1, 1, "Liked Seed", "Seed")
    seed_genre(db, 1, [ELECTRONIC], ["Electronic"])
    like(db, 10, 10, "Artist 10", "Liked")
    seed_genre(db, 10, [ELECTRONIC], ["Electronic"])

    add_track(db, 11, 11, "Artist 11", "Disliked")
    with connect(db) as conn:
        conn.execute("INSERT INTO dislikes(user_id, track_id) VALUES(?, 'tr_11')", (OWNER,))
    add_track(db, 12, 12, "Artist 12", "Muted")
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO artist_prefs(user_id, artist_id, mode) VALUES(?, '12', 'mute')",
            (OWNER,),
        )
    listen(db, 13, 13, "Artist 13", "Played Recent")
    add_track(db, 14, 14, "Artist 14", "Excluded")
    add_track(db, 15, 15, "Alien Artist", "Alien")
    seed_genre(db, 15, [ROCK], ["Rock"])

    chart = [
        raw_track(10, 10, "Artist 10", "Liked"),
        raw_track(11, 11, "Artist 11", "Disliked"),
        raw_track(12, 12, "Artist 12", "Muted"),
        raw_track(13, 13, "Artist 13", "Played Recent"),
        raw_track(14, 14, "Artist 14", "Excluded"),
        raw_track(15, 15, "Alien Artist", "Alien"),
        raw_track(16, 16, "Same Artist", "One"),
        raw_track(17, 16, "Same Artist", "Two"),
        raw_track(18, 16, "Same Artist", "Three"),
    ] + [raw_track(20 + i, 20 + i, f"Good {i}", f"Good Song {i}") for i in range(20)]
    routes = chart_routes({106: chart})
    routes.update(empty_artist_routes(range(1, 100)))
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(
        db, owner_id(db), 10, genre=ELECTRONIC, exclude_ids={"14"}
    )

    assert result["seed"]["mode"] == "genre"
    assert result["seed"]["tags"] == [ELECTRONIC]
    tracks = result["tracks"]
    assert len(tracks) == 10
    ids = [str(item["id"]) for item in tracks]
    assert len(ids) == len(set(ids))
    assert ELECTRONIC in result["seed"]["tags"]
    for bad in ("10", "11", "12", "13", "14", "15"):
        assert bad not in ids
    for item in tracks:
        assert ELECTRONIC in (item.get("umbrellas") or ()), item
    artists = [str(item.get("artist_id")) for item in tracks]
    assert all(left != right for left, right in zip(artists, artists[1:]))
    assert max(artists.count(artist) for artist in set(artists)) <= 2

    with connect(db) as conn:
        queued = {
            row["track_id"]
            for row in conn.execute("SELECT track_id FROM track_enrich_queue").fetchall()
        }
    assert "tr_20" in queued

    rest = client.get(
        "/rest/wave", params={**auth(), "count": 5, "genre": ELECTRONIC}
    ).json()["subsonic-response"]["wave"]
    api = client.get(
        "/api/wave", params={**auth(), "limit": 5, "genre": ELECTRONIC}
    ).json()
    assert rest["seed"] == {
        "mode": "genre",
        "artists": [],
        "chart_used": False,
        "tags": [ELECTRONIC],
    }
    assert api["seed"]["mode"] == "genre"
    assert api["seed"]["tags"] == [ELECTRONIC]


async def test_explicit_genre_wave_expands_pool_without_alien_padding(client, db, monkeypatch):
    calls: list[tuple[str, dict]] = []

    def elec_chart(params):
        limit = int(params.get("limit") or 0)
        if limit <= 50:
            return {"data": [raw_track(100 + i, 500 + i, f"Small {i}") for i in range(2)]}
        return {"data": [raw_track(100 + i, 500 + i, f"Wide {i}") for i in range(20)]}

    routes = chart_routes({106: elec_chart})
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes, calls))

    result = await wave.wave_for_user(db, owner_id(db), 12, genre=ELECTRONIC)

    assert len(result["tracks"]) == 12
    assert any(path == "/chart/106/tracks" and params.get("limit") == 100 for path, params in calls)


async def test_explicit_genre_wave_empty_is_honest_and_error_is_catalog_error(db, monkeypatch):
    routes = chart_routes({})
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    empty = await wave.wave_for_user(db, owner_id(db), 5, genre=ELECTRONIC)
    assert empty["tracks"] == []
    assert empty["seed"]["mode"] == "genre"
    assert empty["seed"]["tags"] == [ELECTRONIC]

    monkeypatch.setattr(catalog, "deezer", fake_deezer({}))
    with pytest.raises(catalog.CatalogError):
        await wave.wave_for_user(db, owner_id(db), 5, genre=ELECTRONIC)

    with pytest.raises(catalog.CatalogError):
        await wave.wave_for_user(db, owner_id(db), 5, genre="Unknown umbrella")


async def test_explicit_subgenre_wave_only_selected_leaf_and_artist_fallback(
    client, db, monkeypatch
):
    # Треки каталога с собственным per-track листьем.
    add_track(db, 200, 200, "Cat Artist", "Deep One")
    track_genres.save_evidence(
        db, "tr_200", "youtube", {"id": "v200", "title": "Deep One", "tags": ["deep house"]}
    )
    add_track(db, 201, 201, "Phonk Artist", "Phonk Song")
    track_genres.save_evidence(
        db, "tr_201", "youtube", {"id": "v201", "title": "Phonk Song", "tags": ["phonk"]}
    )
    for track_id in (210, 211, 212):
        add_track(db, track_id, 210, "Same Artist", f"Deep {track_id}")
        track_genres.save_evidence(
            db,
            f"tr_{track_id}",
            "youtube",
            {"id": f"v{track_id}", "title": f"Deep {track_id}", "tags": ["deep house"]},
        )

    # Артист из вкуса с листом в artist_genres — его топ тоже подходит.
    like(db, 50, 50, "Rep Artist", "Seed")
    seed_genre(db, 50, [ELECTRONIC], ["Deep House"])

    chart = [
        raw_track(300, 300, "Chart Alien", "No Leaf"),
        raw_track(301, 301, "Global Alien", "Global No Leaf"),
    ]
    routes = chart_routes({106: chart, 113: chart}, [chart[1]])
    routes.update(empty_artist_routes(range(1, 400)))
    routes["/artist/50/top"] = {"data": [raw_track(400, 50, "Rep Artist", "Top Deep")]}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(db, owner_id(db), 10, subgenre="Deep House")

    assert result["seed"]["mode"] == "subgenre"
    assert result["seed"]["tags"] == ["Deep House"]
    tracks = result["tracks"]
    ids = [str(item["id"]) for item in tracks]
    assert "200" in ids
    assert "400" in ids
    assert "201" not in ids, "чужой лист не добирается"
    assert "300" not in ids and "301" not in ids, "трек без листа не подменяет поджанр"
    for item in tracks:
        assert "Deep House" in (item.get("leaves") or ()), item
    artists = [str(item.get("artist_id")) for item in tracks]
    assert all(left != right for left, right in zip(artists, artists[1:]))
    assert max(artists.count(artist) for artist in set(artists)) <= 2

    with connect(db) as conn:
        queued = {
            row["track_id"]
            for row in conn.execute("SELECT track_id FROM track_enrich_queue").fetchall()
        }
    assert "tr_300" in queued

    rest = client.get(
        "/rest/wave", params={**auth(), "count": 5, "subgenre": "Deep House"}
    ).json()["subsonic-response"]["wave"]
    api = client.get(
        "/api/wave", params={**auth(), "limit": 5, "subgenre": "Deep House"}
    ).json()
    assert rest["seed"]["mode"] == "subgenre"
    assert rest["seed"]["tags"] == ["Deep House"]
    assert api["seed"]["mode"] == "subgenre"
    assert api["seed"]["tags"] == ["Deep House"]


async def test_subgenre_wave_uses_cached_discovery_and_filters_known_alien(
    db, monkeypatch
):
    routes = chart_routes({})
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    scheduled: list[tuple] = []
    monkeypatch.setattr(
        discovery, "schedule_warm_tag", lambda *args, **kwargs: scheduled.append(("tag", args))
    )
    monkeypatch.setattr(
        discovery, "schedule_warm_track", lambda *args, **kwargs: scheduled.append(("track", args))
    )
    catalog.cache_put(
        db,
        discovery._tag_tracks_key("Deep House"),
        {
            "tracks": [
                raw_track(900, 900, "Discovery Artist", "Discovery Song"),
                raw_track(901, 901, "Alien Artist", "Alien Song"),
            ]
        },
    )
    add_track(db, 901, 901, "Alien Artist", "Alien Song")
    seed_genre(db, 901, [ROCK], ["Rock"])

    result = await wave.wave_for_user(db, owner_id(db), 5, subgenre="Deep House")

    found = {str(item["id"]): item for item in result["tracks"]}
    assert "900" in found, "кэш discovery добавляет кандидата в тонкий лист"
    assert found["900"]["leaves"] == ["Deep House"]
    assert found["900"]["origin"] == "discovery"
    assert "901" not in found, "известный чужой жанр отсекает discovery-кандидата"
    assert scheduled == [], "кэш-хит не запускает фоновый добор"


async def test_wave_schedules_discovery_on_cache_miss_without_waiting(db, monkeypatch):
    routes = chart_routes({})
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    scheduled: list[tuple] = []
    monkeypatch.setattr(
        discovery, "schedule_warm_tag", lambda db_path, tag: scheduled.append(tag)
    )
    monkeypatch.setattr(discovery, "schedule_warm_track", lambda *args, **kwargs: None)

    sub = await wave.wave_for_user(db, owner_id(db), 5, subgenre="Deep House")
    assert sub["tracks"] == []
    assert sub["seed"]["mode"] == "subgenre"
    assert "Deep House" in scheduled
    scheduled.clear()

    genre_result = await wave.wave_for_user(db, owner_id(db), 5, genre=ELECTRONIC)
    assert genre_result["tracks"] == []
    assert genre_result["seed"]["mode"] == "genre"
    assert ELECTRONIC in scheduled


async def test_umbrella_wave_uses_cached_discovery_tracks(db, monkeypatch):
    routes = chart_routes({})
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    catalog.cache_put(
        db,
        discovery._tag_tracks_key(ELECTRONIC),
        {"tracks": [raw_track(910, 910, "Elec Discovery", "Deep Cut")]},
    )
    result = await wave.wave_for_user(db, owner_id(db), 5, genre=ELECTRONIC)
    found = {str(item["id"]) for item in result["tracks"]}
    assert "910" in found
    item = next(t for t in result["tracks"] if str(t["id"]) == "910")
    assert ELECTRONIC in item["umbrellas"]
    assert item["origin"] == "discovery"


async def test_explicit_subgenre_empty_is_honest_and_unknown_is_error(db, monkeypatch):
    # Чужой лист в каталоге есть, но пустой Blues не добирается им.
    add_track(db, 201, 201, "Phonk Artist", "Phonk Song")
    track_genres.save_evidence(
        db, "tr_201", "youtube", {"id": "v201", "title": "Phonk Song", "tags": ["phonk"]}
    )
    routes = chart_routes({})
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    empty = await wave.wave_for_user(db, owner_id(db), 5, subgenre="Blues")
    assert empty["tracks"] == []
    assert empty["seed"]["mode"] == "subgenre"
    assert empty["seed"]["tags"] == ["Blues"]

    with pytest.raises(catalog.CatalogError):
        await wave.wave_for_user(db, owner_id(db), 5, subgenre="Not A Genre")

    # Ошибка каталога при пустом результате — CatalogError, а не тихая пустота.
    monkeypatch.setattr(catalog, "deezer", fake_deezer({}))
    with pytest.raises(catalog.CatalogError):
        await wave.wave_for_user(db, owner_id(db), 5, subgenre="Blues")
