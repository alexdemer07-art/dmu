"""Персональная волна от жанров: пул, квоты, окна истории, exclude, маршруты.

Сеть подменена на границах (`catalog.deezer`, `wave._similar_artists`), а
жанры артистов заведены прямо в кэш `artist_genres` — поэтому тесты быстрые
и детерминированные. Проверяем ровно то, что видит человек: 80/20, ~5%
избранного, окна 7/14/30 дней, исключения и совместимый ответ.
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


def seed_genre(db, artist_id, umbrellas, leaves=()):
    with connect(db) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO artist_genres(artist_id, genres, source, fetched_at) "
            "VALUES(?, ?, 'deezer', datetime('now'))",
            (
                str(artist_id),
                json.dumps({"leaves": list(leaves), "umbrellas": list(umbrellas)}),
            ),
        )


def add_track(db, track_id: int, artist_id: int, artist: str, title: str, duration: int = 200):
    with connect(db) as conn:
        conn.execute("INSERT OR IGNORE INTO artists(id, name) VALUES(?, ?)", (f"ar_{artist_id}", artist))
        conn.execute(
            "INSERT OR IGNORE INTO albums(id, artist_id, name) VALUES(?, ?, ?)",
            (f"al_{artist_id}", f"ar_{artist_id}", f"Album {artist_id}"),
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET album_id = excluded.album_id, "
            "artist_id = excluded.artist_id, title = excluded.title, "
            "duration = excluded.duration",
            (f"tr_{track_id}", f"al_{artist_id}", f"ar_{artist_id}", title, duration),
        )


def like(db, track_id: int, artist_id: int, artist: str, title: str):
    add_track(db, track_id, artist_id, artist, title)
    with connect(db) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO likes(user_id, track_id) VALUES(?, ?)",
            (OWNER, f"tr_{track_id}"),
        )


def listen(
    db,
    track_id: int,
    artist_id: int,
    artist: str,
    title: str,
    *,
    days_ago: int = 0,
    completed: int = 1,
    seconds: int = 200,
):
    add_track(db, track_id, artist_id, artist, title)
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO listens(user_id, track_id, played_at, seconds, completed, source) "
            "VALUES(?, ?, datetime('now', ?), ?, ?, 'phone')",
            (OWNER, f"tr_{track_id}", f"-{days_ago} days", seconds, completed),
        )


def raw_track(
    track_id: int,
    artist_id: int,
    artist: str,
    title: str | None = None,
    *,
    album_id: int | None = None,
    rank: int = 1000,
) -> dict:
    return {
        "id": track_id,
        "title": title or f"Track {track_id}",
        "title_short": title or f"Track {track_id}",
        "title_version": "",
        "duration": 200,
        "explicit_lyrics": False,
        "preview": None,
        "rank": rank,
        "artist": {"id": artist_id, "name": artist},
        "album": {"id": album_id or track_id * 10, "title": f"Album {track_id}"},
    }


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


def empty_artist_routes(artist_ids) -> dict:
    routes: dict = {}
    for artist_id in artist_ids:
        routes[f"/artist/{artist_id}/top"] = {"data": []}
        routes[f"/artist/{artist_id}/related"] = {"data": []}
        routes[f"/artist/{artist_id}/albums"] = {"data": []}
    return routes


def chart_routes(by_genre: dict, explore=None) -> dict:
    routes: dict = {}
    for genre_id in ALL_CHART_GENRES:
        payload = by_genre.get(genre_id, [])
        routes[f"/chart/{genre_id}/tracks"] = payload if callable(payload) else {"data": payload}
    routes["/chart/0/tracks"] = (
        explore if callable(explore) else {"data": explore or []}
    )
    return routes


def owner_id(db) -> str:
    with connect(db) as conn:
        return conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]


def by_id(result: dict) -> dict[str, dict]:
    return {str(item["id"]): item for item in result["tracks"]}


def test_parse_exclude_cleans_prefixes_and_caps_tail():
    assert wave.parse_exclude("tr_1, 2,,tr_3") == {"1", "2", "3"}
    assert wave.parse_exclude("tr_1,tr_2,tr_3", limit=2) == {"2", "3"}
    assert wave.parse_exclude(None) == set()


async def test_personal_wave_quotas_favorites_explore_and_exclude(client, db, monkeypatch):
    # Три давних лайка — это избранное и три семени вкуса (рок + рэп).
    like(db, 1, 1, "Artist 1", "Fav One")
    like(db, 2, 2, "Artist 2", "Fav Two")
    like(db, 3, 3, "Artist 3", "Fav Three")
    seed_genre(db, 1, [ROCK], ["Rock"])
    seed_genre(db, 2, [HIPHOP], ["Hip-Hop / Rap"])
    seed_genre(db, 3, [ROCK], ["Rock"])

    rock_core = [raw_track(1000 + i, 1000 + i, f"Core Rock {i}") for i in range(40)]
    rap_core = [raw_track(2000 + i, 2000 + i, f"Core Rap {i}") for i in range(40)]
    explore = [raw_track(5000 + i, 5000 + i, f"Explore {i}") for i in range(30)]

    routes = chart_routes({152: rock_core, 116: rap_core}, explore)
    routes.update(empty_artist_routes([1, 2, 3]))
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(db, owner_id(db), 50)

    assert result["seed"]["mode"] == "history"
    assert result["seed"]["artists"] == []
    assert set(result["seed"]["tags"]) == {ROCK, HIPHOP}
    assert result["seed"]["chart_used"] is True
    tracks = result["tracks"]
    assert len(tracks) == 50
    favorites = [t for t in tracks if t.get("origin") == "favorite"]
    exploration = [t for t in tracks if t.get("origin") == "chart"]
    core_new = [
        t
        for t in tracks
        if t.get("origin") == "genre" and not t.get("favorite")
    ]
    assert len(favorites) == 3
    assert len(exploration) == 10
    assert len(core_new) == 37
    ids = [str(t["id"]) for t in tracks]
    assert len(ids) == len(set(ids))

    excluded = await wave.wave_for_user(
        db, owner_id(db), 50, exclude_ids=wave.parse_exclude("tr_1000,2000")
    )
    excluded_ids = {str(t["id"]) for t in excluded["tracks"]}
    assert "1000" not in excluded_ids and "2000" not in excluded_ids
    assert len(excluded["tracks"]) == 50


async def test_history_windows_familiar_7_days_and_favorites_30_days(client, db):
    like(db, 1, 1, "Artist 1", "Old Like")
    like(db, 2, 1, "Artist 1", "Listened Like")
    like(db, 3, 1, "Artist 1", "Very Old Like")
    listen(db, 2, 1, "Artist 1", "Listened Like", days_ago=10, completed=0, seconds=20)
    listen(db, 3, 1, "Artist 1", "Very Old Like", days_ago=40, completed=1)
    listen(db, 4, 4, "Artist 4", "Recent Full", days_ago=2, completed=1)
    listen(db, 5, 5, "Artist 5", "Week Old Full", days_ago=8, completed=1)
    listen(db, 6, 6, "Artist 6", "Recent Skip", days_ago=1, completed=0, seconds=10)
    like(db, 7, 7, "Artist 7", "Liked Only")

    history_data = wave.read_history(db, OWNER)

    familiar = {wave.bare_artist(artist) for artist in history_data["familiar_artists"]}
    assert familiar == {"1", "4", "7"}

    favorite_ids = {str(item["id"]) for item in history_data["favorites"]}
    assert favorite_ids == {"1", "3", "7"}, "лайк без проигрывания 30 дней — избранное"


async def test_personal_wave_applies_liked_played_disliked_muted_and_exclude(
    client, db, monkeypatch
):
    like(db, 10, 1, "Artist 1", "Old Favorite")
    seed_genre(db, 1, [ROCK], ["Rock"])

    # Лайк, который недавно звучал: не избранное и не должен вернуться.
    like(db, 11, 2, "Artist 2", "Liked Recent")
    listen(db, 11, 2, "Artist 2", "Liked Recent", days_ago=2, completed=1)
    seed_genre(db, 2, [ROCK], ["Rock"])

    listen(db, 12, 3, "Artist 3", "Played Recent", days_ago=2, completed=1)
    seed_genre(db, 3, [ROCK], ["Rock"])

    add_track(db, 13, 4, "Artist 4", "Disliked")
    add_track(db, 14, 5, "Artist 5", "Muted")
    add_track(db, 15, 6, "Artist 6", "Excluded")
    add_track(db, 16, 7, "Artist 7", "Good Core")
    with connect(db) as conn:
        conn.execute("INSERT INTO dislikes(user_id, track_id) VALUES(?, 'tr_13')", (owner_id(db),))
        conn.execute(
            "INSERT INTO artist_prefs(user_id, artist_id, mode) VALUES(?, '5', 'mute')",
            (owner_id(db),),
        )

    core = [
        raw_track(11, 2, "Artist 2", "Liked Recent"),
        raw_track(12, 3, "Artist 3", "Played Recent"),
        raw_track(13, 4, "Artist 4", "Disliked"),
        raw_track(14, 5, "Artist 5", "Muted"),
        raw_track(15, 6, "Artist 6", "Excluded"),
        raw_track(16, 7, "Artist 7", "Good Core"),
    ]
    routes = chart_routes({152: core}, [])
    routes.update(empty_artist_routes(range(1, 18)))
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(
        db, OWNER, 10, exclude_ids=wave.parse_exclude("tr_15")
    )
    found = by_id(result)

    assert "10" in found, "давний лайк возвращается как избранное"
    assert "16" in found
    for bad in ("11", "12", "13", "14", "15"):
        assert bad not in found, f"трек {bad} не должен попасть в волну"


async def test_personal_wave_expands_pool_when_new_candidates_are_scarce(
    client, db, monkeypatch
):
    like(db, 1, 1, "Artist 1", "Fav")
    seed_genre(db, 1, [ROCK], ["Rock"])

    calls: list[tuple[str, dict]] = []

    def rock_chart(params):
        limit = int(params.get("limit") or 0)
        if limit <= 50:
            return {"data": [raw_track(3100 + i, 3100 + i, f"Round0 {i}") for i in range(2)]}
        return {"data": [raw_track(3100 + i, 3100 + i, f"New {i}") for i in range(20)]}

    routes = chart_routes(
        {152: rock_chart},
        [raw_track(4000 + i, 4000 + i, f"Explore {i}") for i in range(10)],
    )
    routes.update(empty_artist_routes(range(1, 5)))
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes, calls))

    result = await wave.wave_for_user(db, OWNER, 12)

    assert len(result["tracks"]) == 12
    ids = {str(item["id"]) for item in result["tracks"]}
    assert "3105" in ids, "второй раунд расширил пул и добрал новые треки"
    assert any(path == "/chart/152/tracks" and params.get("limit") == 100 for path, params in calls)


async def test_personal_wave_reports_catalog_failure_instead_of_short_list(
    client, db, monkeypatch
):
    listen(db, 9, 1, "Artist 1", "Heard", days_ago=2, completed=1)
    seed_genre(db, 1, [ROCK], ["Rock"])
    monkeypatch.setattr(catalog, "deezer", fake_deezer({}))

    with pytest.raises(catalog.CatalogError):
        await wave.wave_for_user(db, OWNER, 10)


async def test_wave_routes_send_genre_explanation_and_accept_exclude(client, db, monkeypatch):
    like(db, 1, 1, "Artist 1", "Fav")
    seed_genre(db, 1, [ROCK], ["Rock"])
    core = [raw_track(1000 + i, 1000 + i, f"Core {i}") for i in range(30)]
    explore = [raw_track(5000 + i, 5000 + i, f"Explore {i}") for i in range(10)]
    routes = chart_routes({152: core}, explore)
    routes.update(empty_artist_routes(range(1, 3)))
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    rest = client.get(
        "/rest/wave",
        params={**auth(), "count": 10, "exclude": "tr_1000,tr_1001"},
    ).json()["subsonic-response"]["wave"]
    rest_ids = {song["id"] for song in rest["song"]}
    assert len(rest["song"]) == 10
    assert "tr_1000" not in rest_ids and "tr_1001" not in rest_ids
    assert rest["seed"]["mode"] == "history"
    assert rest["seed"]["tags"] == [ROCK]
    assert rest["seed"]["artists"] == []

    api = client.get(
        "/api/wave", params={**auth(), "limit": 10, "exclude": "tr_1002"}
    ).json()
    api_ids = {track["id"] for track in api["tracks"]}
    assert "1002" not in api_ids
    assert api["seed"]["mode"] == "history"
    assert any(track.get("source") == "deezer" for track in api["tracks"])


async def test_fresh_release_of_liked_artist_lands_in_core_new(client, db, monkeypatch):
    like(db, 1, 1, "Artist 1", "Fav")
    seed_genre(db, 1, [ROCK], ["Rock"])

    routes = chart_routes({}, [])
    routes.update(empty_artist_routes([1]))
    routes["/artist/1/albums"] = {
        "data": [
            {
                "id": 777,
                "title": "New Album",
                "cover": "cover.jpg",
                "release_date": "2026-01-01",
            }
        ]
    }
    routes["/album/777/tracks"] = {
        "data": [
            {
                "id": 888,
                "title": "Fresh Song",
                "duration": 200,
                "artist": {"id": 1, "name": "Artist 1"},
            }
        ]
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(db, OWNER, 10)
    found = by_id(result)

    assert "888" in found
    assert found["888"]["title"] == "Fresh Song"
    assert found["888"]["origin"] == "new"
    assert found["888"]["familiar"] is True


async def test_wave_without_history_stays_chart_onboarding(client, db, monkeypatch):
    routes = {"/chart/0/tracks": {"data": [raw_track(10, 5, "Chart One", "Hit")]}}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(db, OWNER, 5)

    assert result["seed"]["mode"] == "chart"
    assert result["seed"]["artists"] == []
    assert result["seed"]["tags"] == []
    assert [item["id"] for item in result["tracks"]] == ["10"]


# --- смягчённые жанровые доли, честное избранное, демоция недавних ---------

ROCK_IDS = range(10000, 10050)
HIPHOP_IDS = range(11000, 11050)
ELEC_IDS = range(12000, 12050)
POP_IDS = range(13000, 13050)
EXPLORE_IDS = range(14000, 14010)


def _genre_chart(ids, artist_base):
    return [
        raw_track(track_id, artist_base + i, f"A{artist_base + i}")
        for i, track_id in enumerate(ids)
    ]


async def test_personal_wave_gives_softened_shares_to_every_liked_genre(client, db, monkeypatch):
    # 2 рок-артиста, по одному рэп/электро/поп — рок доминирует, но все слышны.
    like(db, 1, 1, "Rock One", "R1")
    like(db, 2, 2, "Rock Two", "R2")
    like(db, 3, 3, "Rap One", "H1")
    like(db, 4, 4, "Elec One", "E1")
    like(db, 5, 5, "Pop One", "P1")
    seed_genre(db, 1, [ROCK], ["Rock"])
    seed_genre(db, 2, [ROCK], ["Rock"])
    seed_genre(db, 3, [HIPHOP], ["Hip-Hop / Rap"])
    seed_genre(db, 4, ["Electronic"], ["Electronic"])
    seed_genre(db, 5, ["Pop"], ["Pop"])

    routes = chart_routes(
        {
            152: _genre_chart(ROCK_IDS, 7000),
            116: _genre_chart(HIPHOP_IDS, 8000),
            106: _genre_chart(ELEC_IDS, 9000),
            113: _genre_chart(ELEC_IDS, 9000),
            132: _genre_chart(POP_IDS, 9500),
        },
        [raw_track(i, 6000 + i, f"Exp {i}") for i in EXPLORE_IDS],
    )
    routes.update(empty_artist_routes(range(1, 10)))
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(db, OWNER, 50)
    tags = set(result["seed"]["tags"])
    assert {"Rock & Alternative", "Hip-Hop & R&B", "Electronic", "Pop"} <= tags

    def family(track):
        tid = int(track["id"])
        if tid in ROCK_IDS:
            return ROCK
        if tid in HIPHOP_IDS:
            return HIPHOP
        if tid in ELEC_IDS:
            return "Electronic"
        if tid in POP_IDS:
            return "Pop"
        return "other"

    counts = {}
    for track in result["tracks"]:
        name = family(track)
        counts[name] = counts.get(name, 0) + 1
    assert counts.get("Electronic", 0) >= 4, counts
    assert counts.get("Pop", 0) >= 1, counts
    assert counts.get(ROCK, 0) > counts.get("Electronic", 0)
    assert len(result["tracks"]) == 50


async def test_favorites_rotate_across_artists_and_chunks(client, db, monkeypatch):
    for i in range(1, 7):
        like(db, i, i, f"Fav Artist {i}", f"Fav {i}")
        seed_genre(db, i, [ROCK], ["Rock"])
    routes = chart_routes(
        {152: _genre_chart(ROCK_IDS, 7000)},
        [raw_track(i, 6000 + i, f"Exp {i}") for i in EXPLORE_IDS],
    )
    routes.update(empty_artist_routes(range(1, 10)))
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    first = await wave.wave_for_user(db, OWNER, 50)
    fav_first = [t for t in first["tracks"] if t.get("origin") == "favorite"]
    assert len(fav_first) == 3
    first_artists = {t["artist"] for t in fav_first}
    assert len(first_artists) == 3, "по одному треку с разных артистов"

    exclude = ",".join("tr_" + str(t["id"]) for t in fav_first)
    second = await wave.wave_for_user(db, OWNER, 50, exclude_ids=wave.parse_exclude(exclude))
    fav_second = [t for t in second["tracks"] if t.get("origin") == "favorite"]
    assert len(fav_second) == 3
    second_artists = {t["artist"] for t in fav_second}
    assert second_artists.isdisjoint(first_artists), "следующий кусок — другие артисты"


async def test_recent_artist_is_demoted_not_banned(client, db, monkeypatch):
    like(db, 1, 1, "Fav", "Fav Song")
    seed_genre(db, 1, [ROCK], ["Rock"])
    chart = [
        raw_track(9101, 500, "Recent Artist", "Recent 1"),
        raw_track(9102, 500, "Recent Artist", "Recent 2"),
    ] + [
        raw_track(9200 + i, 600 + i, f"Other {i}", f"Other Song {i}")
        for i in range(45)
    ]
    routes = chart_routes(
        {152: chart},
        [raw_track(i, 6000 + i, f"Exp {i}") for i in EXPLORE_IDS],
    )
    routes.update(empty_artist_routes(range(1, 5)))
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    # В очереди клиента трек уже заведён в каталог (persist_tracks), поэтому
    # сервер по exclude находит его артиста.
    add_track(db, 9101, 500, "Recent Artist", "Recent 1")

    result = await wave.wave_for_user(db, OWNER, 50, exclude_ids={"9101"})
    ids = {str(t["id"]) for t in result["tracks"]}
    # 9101 исключён по id, а 9102 того же недавнего артиста уходит в конец
    # приоритета и не попадает, пока хватает других артистов.
    assert "9101" not in ids
    assert "9102" not in ids
    assert any(t_id.startswith("92") for t_id in ids)
