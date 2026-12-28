"""«Главная»: серверные полки — новинки любимых артистов с окном и ротацией."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import catalog, charts, home, wave
from app.config import Settings
from app.db import connect
from app.main import create_app

UTC = timezone.utc
NOW = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)  # 13:00 МСК, 19 декабря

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


def user_id(db) -> str:
    with connect(db) as conn:
        return conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]


def seed_like(db, track_id: int, artist_id: int, artist: str, title: str, created: str = "2026-01-01 00:00:00"):
    with connect(db) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO artists(id, name) VALUES(?, ?)",
            (f"ar_{artist_id}", artist),
        )
        conn.execute(
            "INSERT OR IGNORE INTO albums(id, artist_id, name) VALUES(?, ?, ?)",
            (f"al_{artist_id}", f"ar_{artist_id}", f"Album {artist_id}"),
        )
        conn.execute(
            "INSERT OR IGNORE INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES(?, ?, ?, ?, 200)",
            (f"tr_{track_id}", f"al_{artist_id}", f"ar_{artist_id}", title),
        )
        conn.execute(
            "INSERT OR IGNORE INTO likes(user_id, track_id, created_at) VALUES(?, ?, ?)",
            (user_id(db), f"tr_{track_id}", created),
        )


def seed_mute(db, artist_id: int):
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO artist_prefs(user_id, artist_id, mode) VALUES(?, ?, 'mute')",
            (user_id(db), str(artist_id)),
        )


def raw_track(track_id: int, artist_id: int, artist: str, title: str, track_no: int = 1) -> dict:
    return {
        "id": track_id,
        "title": title,
        "title_short": title,
        "duration": 200,
        "explicit_lyrics": False,
        "preview": None,
        "track_position": track_no,
        "artist": {"id": artist_id, "name": artist},
    }


def fake_deezer(routes: dict, calls: list | None = None):
    async def deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        if calls is not None:
            calls.append(path)
        if path not in routes:
            raise catalog.CatalogError(f"Deezer unavailable: {path}")
        payload = routes[path]
        if isinstance(payload, Exception):
            raise payload
        return payload

    return deezer


# --- чистые функции --------------------------------------------------------


def test_release_window_is_seven_full_days():
    today = datetime(2026, 12, 19).date()
    assert home.is_fresh_release("2026-12-19", today)  # вышел сегодня
    assert home.is_fresh_release("2026-12-13", today)  # 6 дней — ещё в окне
    assert not home.is_fresh_release("2026-12-12", today)  # ровно 7 дней — уже не новинка
    assert not home.is_fresh_release("2026-12-20", today)  # из будущего
    assert not home.is_fresh_release("", today)
    assert not home.is_fresh_release("not-a-date", today)


def test_rotation_gives_three_tracks_a_day_around_the_album():
    tracks = [{"id": i, "title": f"T{i}"} for i in range(7)]
    day0 = [t["id"] for t in home.rotate_release_tracks(tracks, 0)]
    day1 = [t["id"] for t in home.rotate_release_tracks(tracks, 1)]
    day2 = [t["id"] for t in home.rotate_release_tracks(tracks, 2)]
    assert day0 == [0, 1, 2]
    assert day1 == [3, 4, 5]
    assert day2 == [6, 0, 1]  # по кругу, не пусто
    # Мелочь: из одного трека всегда один и тот же.
    assert [t["id"] for t in home.rotate_release_tracks(tracks[:1], 5)] == [0]


# --- полка новинок ---------------------------------------------------------


async def _routes_for_rotation():
    today = datetime(2026, 12, 19, 10, 0, tzinfo=UTC).astimezone(charts.MSK).date()
    return {
        "/artist/27/albums": {
            "data": [
                {"id": 900, "title": "Fresh", "release_date": (today - timedelta(days=1)).isoformat()},
                {"id": 901, "title": "Old", "release_date": (today - timedelta(days=10)).isoformat()},
            ]
        },
        "/album/900/tracks": {
            "data": [
                raw_track(1, 27, "Daft Punk", "One", 1),
                raw_track(2, 27, "Daft Punk", "Two", 2),
                raw_track(3, 27, "Daft Punk", "Three", 3),
                raw_track(4, 27, "Daft Punk", "Four", 4),
                raw_track(5, 27, "Daft Punk", "Five", 5),
                raw_track(6, 27, "Daft Punk", "Six", 6),
            ]
        },
        "/album/901/tracks": {"data": []},
    }


async def test_new_releases_only_liked_artists_and_fresh_window(db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    monkeypatch.setattr(catalog, "deezer", fake_deezer(await _routes_for_rotation()))

    result = await home.home_shelves(db, user_id(db), force=True, now=NOW)
    shelves = result["shelves"]
    assert [s["key"] for s in shelves] == ["new_releases"]
    shelf = shelves[0]
    ids = [s["id"] for s in shelf["songs"]]
    # Release 900 (age 1 день) — ротация даёт 3 трека (3,4,5), а не весь альбом.
    assert ids == ["tr_4", "tr_5", "tr_6"]
    assert all(s["id"].startswith("tr_") and s["albumId"] == "al_900" for s in shelf["songs"])


async def test_new_releases_newer_first_and_rotation_next_day(db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    routes = await _routes_for_rotation()
    today = NOW.astimezone(charts.MSK).date()
    routes["/artist/28/albums"] = {
        "data": [{"id": 902, "title": "Newer", "release_date": (today - timedelta(days=0)).isoformat()}]
    }
    routes["/album/902/tracks"] = {
        "data": [
            raw_track(11, 28, "AC/DC", "A", 1),
            raw_track(12, 28, "AC/DC", "B", 2),
            raw_track(13, 28, "AC/DC", "C", 3),
            raw_track(14, 28, "AC/DC", "D", 4),
        ]
    }
    seed_like(db, 556, 28, "AC/DC", "Back In Black")
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    first = (await home.home_shelves(db, user_id(db), force=True, now=NOW))["shelves"][0]
    ids = [s["id"] for s in first["songs"]]
    # 902 вышел сегодня — его 3 трека впереди; 900 (вчера) — свои 3.
    assert ids == ["tr_11", "tr_12", "tr_13", "tr_4", "tr_5", "tr_6"]

    # Следующий день: 902 (age 1) показывает уже следующий срез.
    next_day = NOW + timedelta(days=1)
    second = (await home.home_shelves(db, user_id(db), force=True, now=next_day))["shelves"][0]
    second_ids = [s["id"] for s in second["songs"]]
    assert second_ids[:3] == ["tr_14", "tr_11", "tr_12"]  # по кругу на альбоме из 4 треков


async def test_new_releases_drops_expired_releases_after_seven_days(db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    routes = await _routes_for_rotation()
    routes.update(_all_genre_chart_routes())
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    later = NOW + timedelta(days=7)  # релизу 900 будет 8 дней — уже не новинка
    result = await home.home_shelves(db, user_id(db), force=True, now=later)
    assert all(s["key"] != "new_releases" for s in result["shelves"])


async def test_new_releases_filters_liked_disliked_muted_and_duplicates(db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    seed_like(db, 557, 27, "Daft Punk", "One")  # лайкнул трек, который в новом альбоме
    seed_like(db, 558, 29, "Muted Artist", "Muted Song")
    seed_mute(db, 29)
    today = NOW.astimezone(charts.MSK).date()
    routes = {
        "/artist/27/albums": {
            "data": [{"id": 900, "title": "Fresh", "release_date": today.isoformat()}]
        },
        "/album/900/tracks": {
            "data": [
                raw_track(1, 27, "Daft Punk", "One", 1),  # лайкнут — уйдёт
                raw_track(2, 27, "Daft Punk", "Two", 2),
                raw_track(3, 27, "Daft Punk", "Two (Remastered)", 3),  # дубль по track_key — уйдёт
            ]
        },
        "/artist/29/albums": {
            "data": [{"id": 903, "title": "Muted", "release_date": today.isoformat()}]
        },
        "/album/903/tracks": {
            "data": [raw_track(21, 29, "Muted Artist", "Hidden", 1)]
        },
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    with connect(db) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES('tr_2', 'al_27', 'ar_27', 'Two', 200)"
        )

    shelf = (await home.home_shelves(db, user_id(db), force=True, now=NOW))["shelves"][0]
    ids = [s["id"] for s in shelf["songs"]]
    assert "tr_1" not in ids, "лайкнутый трек в новинках не нужен"
    assert ids.count("tr_2") == 1 and "tr_3" not in ids, "дубль по названию без ремастера"
    assert "tr_21" not in ids, "заглушенный артист не показывается"

    # Дизлайк убирает конкретный трек.
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO dislikes(user_id, track_id) VALUES(?, 'tr_2')",
            (user_id(db),),
        )
    shelf = (await home.home_shelves(db, user_id(db), force=True, now=NOW))["shelves"][0]
    assert "tr_2" not in [s["id"] for s in shelf["songs"]]


async def test_new_releases_cap_is_fifty_tracks(db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    today = NOW.astimezone(charts.MSK).date()
    albums = []
    routes = {}
    for album_index in range(20):  # 20 альбомов × 3 трека = 60 > 50
        album_id = 1000 + album_index
        albums.append(
            {"id": album_id, "title": f"Album {album_index}", "release_date": today.isoformat()}
        )
        routes[f"/album/{album_id}/tracks"] = {
            "data": [
                raw_track(album_index * 10 + n, 27, "Daft Punk", f"A{album_index} T{n}", n + 1)
                for n in range(3)
            ]
        }
    routes["/artist/27/albums"] = {"data": albums}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    shelf = (await home.home_shelves(db, user_id(db), force=True, now=NOW))["shelves"][0]
    assert len(shelf["songs"]) == 50


async def test_home_cache_six_hours_and_force_rebuild(db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    routes = await _routes_for_rotation()
    calls: list[str] = []
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes, calls))

    await home.home_shelves(db, user_id(db), force=False, now=NOW)
    first_calls = len(calls)
    assert first_calls > 0
    # Второй заход — из кэша, сеть не дёргается.
    await home.home_shelves(db, user_id(db), force=False, now=NOW)
    assert len(calls) == first_calls
    # force=1 — пересобирает.
    await home.home_shelves(db, user_id(db), force=True, now=NOW)
    assert len(calls) > first_calls


async def test_concurrent_home_requests_share_one_build(db, monkeypatch):
    """Телефон и ПК открыли Главную разом — одна сборка, вторая получает кэш."""
    import asyncio

    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    routes = await _routes_for_rotation()
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    builds = 0
    original = home._build_shelves

    async def counting_build(*args, **kwargs):
        nonlocal builds
        builds += 1
        return await original(*args, **kwargs)

    monkeypatch.setattr(home, "_build_shelves", counting_build)

    first, second = await asyncio.gather(
        home.home_shelves(db, user_id(db), force=False, now=NOW),
        home.home_shelves(db, user_id(db), force=False, now=NOW),
    )
    assert first["shelves"] == second["shelves"]
    assert builds == 1


async def test_new_releases_fan_out_capped_to_freshest_liked_artists(db, monkeypatch):
    """Сотни лайкнутых артистов не превращаются в сотни запросов к Deezer разом."""
    total = home.NEW_RELEASES_ARTISTS_MAX + 20
    for index in range(total):
        seed_like(
            db,
            2000 + index,
            100 + index,
            f"Artist {index}",
            "Song",
            created=f"2025-01-01 00:00:{index:02d}",
        )
    calls: list[str] = []
    routes = _all_genre_chart_routes()
    for index in range(total):
        routes[f"/artist/{100 + index}/albums"] = {"data": []}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes, calls))

    result = await home.home_shelves(db, user_id(db), force=True, now=NOW)
    assert result["status"] == "ok"
    asked = {
        int(path.split("/")[2])
        for path in calls
        if path.startswith("/artist/") and path.endswith("/albums")
    }
    # Только свежие лайки (index=20..59 → artist id 120..159); самые старые
    # (index=0..19 → 100..119) не спрашивались вовсе.
    assert len(asked) == home.NEW_RELEASES_ARTISTS_MAX
    assert asked == set(range(100 + 20, 100 + total))


async def test_new_releases_take_cached_albums_of_old_liked_artists(db, monkeypatch):
    """Старый любимый артист со свежим кэшем альбомов даёт новинки без запроса."""
    today = NOW.astimezone(charts.MSK).date()
    # Свежие лайки — их списки альбомов сервер спрашивает в сети, а они пустые.
    for index in range(home.NEW_RELEASES_ARTISTS_MAX):
        seed_like(
            db,
            3000 + index,
            700 + index,
            f"Fresh {index}",
            "Song",
            created=f"2025-02-01 00:00:{index:02d}",
        )
    # Старый любимый артист: лайк самый старый, но список альбомов уже в кэше.
    seed_like(
        db, 3041, 41, "Old Favorite", "Song", created="2025-01-01 00:00:00"
    )
    catalog.cache_put(
        db,
        home._albums_cache_key("41"),
        {"data": [{"id": 910, "title": "Fresh Old", "release_date": today.isoformat()}]},
    )
    routes = _all_genre_chart_routes()
    routes["/album/910/tracks"] = {
        "data": [raw_track(901, 41, "Old Favorite", "New Song", 1)]
    }
    for index in range(home.NEW_RELEASES_ARTISTS_MAX):
        routes[f"/artist/{700 + index}/albums"] = {"data": []}
    calls: list[str] = []
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes, calls))

    result = await home.home_shelves(db, user_id(db), force=True, now=NOW)
    shelf = next(s for s in result["shelves"] if s["key"] == "new_releases")
    assert [song["id"] for song in shelf["songs"]] == ["tr_901"]
    assert "/artist/41/albums" not in calls


def _caching_deezer(routes: dict, calls: list):
    """Как настоящий `catalog.deezer`, но на фикстурах: успех пишется в кэш."""
    base = fake_deezer(routes, calls)

    async def deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        payload = await base(path, params, db_path, ttl=ttl)
        catalog.cache_put(db_path, catalog._cache_key(path, params), payload)
        return payload

    return deezer


async def test_refresh_liked_albums_warms_each_artist_once(db, monkeypatch):
    """Фоновый догрев обходит любимых артистов по одному и не повторяет свежих."""
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    seed_like(db, 556, 28, "AC/DC", "Back In Black")
    routes = {
        "/artist/27/albums": {"data": []},
        "/artist/28/albums": {"data": []},
    }
    calls: list[str] = []
    monkeypatch.setattr(catalog, "deezer", _caching_deezer(routes, calls))

    assert await home.refresh_liked_albums(db) == 1
    assert await home.refresh_liked_albums(db) == 1
    assert await home.refresh_liked_albums(db) == 0
    assert sorted(calls) == ["/artist/27/albums", "/artist/28/albums"]


async def test_refresh_liked_albums_renews_stale_cache(db, monkeypatch):
    """Протухший за 12 часов список альбомов обновляется заново."""
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    key = home._albums_cache_key("27")
    catalog.cache_put(db, key, {"data": [{"id": 1, "release_date": "2020-01-01"}]})
    with connect(db) as conn:
        conn.execute(
            "UPDATE catalog_cache SET fetched_at = datetime('now', '-13 hours') "
            "WHERE key = ?",
            (key,),
        )
    routes = {
        "/artist/27/albums": {
            "data": [{"id": 2, "title": "Fresh", "release_date": "2026-12-19"}]
        }
    }
    calls: list[str] = []
    monkeypatch.setattr(catalog, "deezer", _caching_deezer(routes, calls))

    assert await home.refresh_liked_albums(db) == 1
    assert calls == ["/artist/27/albums"]
    assert await home.refresh_liked_albums(db) == 0


async def test_refresh_liked_albums_skips_cooled_artist(db, monkeypatch):
    """Битый артист в паузе не блокирует догрев остальных."""
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    seed_like(db, 556, 28, "AC/DC", "Back In Black")
    routes = {
        "/artist/27/albums": {"data": []},
        "/artist/28/albums": {"data": []},
    }
    calls: list[str] = []
    monkeypatch.setattr(catalog, "deezer", _caching_deezer(routes, calls))

    assert await home.refresh_liked_albums(db, skip={"27"}) == 1
    assert calls == ["/artist/28/albums"]


async def test_home_endpoint_shape_and_persist(client, db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    routes = await _routes_for_rotation()
    # Ручка /api/home берёт реальную дату, а не NOW: ставим свежий релиз
    # относительно сегодняшнего дня, чтобы тест не протухал со временем.
    today = datetime.now(UTC).astimezone(charts.MSK).date()
    routes["/artist/27/albums"]["data"][0]["release_date"] = (
        today - timedelta(days=1)
    ).isoformat()
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    body = client.get("/api/home", params=auth()).json()
    assert body["status"] == "ok"
    assert body["shelves"][0]["key"] == "new_releases"
    song = body["shelves"][0]["songs"][0]
    assert song["id"].startswith("tr_") and song["artistId"] == "ar_27"
    # Треки заведены в каталог до карточек — сразу играются.
    with connect(db) as conn:
        assert conn.execute("SELECT 1 FROM tracks WHERE id = ?", (song["id"],)).fetchone()


async def test_home_endpoint_reports_catalog_failure_when_nothing_built(client, db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")

    async def broken(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        raise catalog.CatalogError("Deezer unavailable: boom")

    monkeypatch.setattr(catalog, "deezer", broken)
    body = client.get("/api/home", params=auth()).json()
    assert body["status"] == "failed"
    assert "Deezer" in body["error"]


# --- жанровые полки и чарты ------------------------------------------------


def _chart_card(track_id: str, artist_id: str, artist: str, title: str) -> dict:
    return {
        "id": track_id,
        "title": title,
        "artist": artist,
        "artist_id": artist_id,
        "album": f"Album {track_id}",
        "album_id": str(int(track_id) * 10),
        "duration": 200,
        "cover": None,
        "preview": None,
        "explicit": False,
        "source": "deezer",
    }


def _all_genre_chart_routes(per_genre: int = 1) -> dict:
    from app.genres import UMBRELLA_DEEZER_GENRES

    routes = {}
    seq = 1000
    for ids in UMBRELLA_DEEZER_GENRES.values():
        for gid in ids:
            data = []
            for i in range(per_genre):
                seq += 1
                data.append(raw_track(seq, 500 + seq, f"Artist {seq}", f"Chart {seq}", i + 1))
            routes[f"/chart/{gid}/tracks"] = {"data": data}
    return routes


def _write_chart(db, which: str, tracks: list[dict]) -> None:
    import json

    from app.charts import _META_KEYS

    with connect(db) as conn:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (_META_KEYS[which], json.dumps({"date_msk": "2026-12-19", "built_at": "x", "tracks": tracks})),
        )


async def test_genre_shelves_fill_four_defaults_for_empty_profile(db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")  # лайк есть, но жанров ещё нет
    routes = _all_genre_chart_routes()
    routes["/artist/27/albums"] = {"data": []}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await home.home_shelves(db, user_id(db), force=True, now=NOW)
    shelves = result["shelves"]
    genre_shelves = [s for s in shelves if s["kind"] == "genre"]
    assert len(genre_shelves) == 4
    keys = [s["key"] for s in genre_shelves]
    assert keys == [
        "genre:Pop",
        "genre:Hip-Hop & R&B",
        "genre:Rock & Alternative",
        "genre:Electronic",
    ]
    assert all(s["songs"] for s in genre_shelves)


async def test_genre_shelves_use_top_profile_genre_then_defaults(db, monkeypatch):
    import json

    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO artist_genres(artist_id, genres, source, fetched_at) "
            "VALUES('27', ?, 'deezer', datetime('now'))",
            (json.dumps({"leaves": ["Rock"], "umbrellas": ["Rock & Alternative"]}),),
        )
    routes = _all_genre_chart_routes()
    routes["/artist/27/albums"] = {"data": []}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    shelf_keys = [
        s["key"]
        for s in (await home.home_shelves(db, user_id(db), force=True, now=NOW))["shelves"]
    ]
    assert shelf_keys[:4] == [
        "genre:Rock & Alternative",
        "genre:Pop",
        "genre:Hip-Hop & R&B",
        "genre:Electronic",
    ]


async def test_genre_shelf_caps_two_tracks_per_artist_and_excludes_liked(db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    today = NOW.astimezone(charts.MSK).date()
    same_artist = raw_track(301, 301, "Same Artist", "Chart A", 1)
    routes = _all_genre_chart_routes()
    routes["/chart/132/tracks"] = {
        "data": [
            same_artist,
            raw_track(302, 301, "Same Artist", "Chart B", 2),
            raw_track(303, 301, "Same Artist", "Chart C", 3),
            raw_track(304, 304, "Other Artist", "Chart D", 1),
        ]
    }
    routes["/artist/27/albums"] = {"data": []}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    shelf = next(
        s
        for s in (await home.home_shelves(db, user_id(db), force=True, now=NOW))["shelves"]
        if s["key"] == "genre:Pop"
    )
    same = [s for s in shelf["songs"] if s["artistId"] == "ar_301"]
    assert len(same) == 2
    assert [s["id"] for s in same] == ["tr_301", "tr_302"]
    assert len(shelf["songs"]) <= 12
    # Раскладка по кругу: два трека одного артиста не идут подряд.
    ids = [s["artistId"] for s in shelf["songs"]]
    assert all(ids[i] != ids[i + 1] for i in range(len(ids) - 1)), ids


async def test_genre_shelf_is_wave_preview_with_subgenres_and_no_alien(db, monkeypatch):
    import json

    from app.genres import LEAF_TO_UMBRELLA, LEAVES

    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    routes = _all_genre_chart_routes()
    routes["/artist/27/albums"] = {"data": []}
    routes["/chart/106/tracks"] = {
        "data": [
            raw_track(801, 801, "Electronic Artist", "Elec One", 1),
            raw_track(9999, 9999, "Alien Artist", "Alien Song", 1),
        ]
    }
    routes["/chart/113/tracks"] = {"data": [raw_track(802, 802, "Elec Two", "Elec Two", 1)]}
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO artist_genres(artist_id, genres, source, fetched_at) "
            "VALUES('9999', ?, 'deezer', datetime('now'))",
            (json.dumps({"leaves": ["Rock"], "umbrellas": ["Rock & Alternative"]}),),
        )
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    # В каталоге есть треки с per-track листьями: только они и должны попасть в чипы.
    from app import track_genres

    with connect(db) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_801', 'Electronic Artist')")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_802', 'Elec Two')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title) VALUES('tr_801', 'ar_801', 'Elec One')"
        )
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title) VALUES('tr_802', 'ar_802', 'Elec Two')"
        )
    track_genres.save_evidence(db, "tr_801", "deezer", {"genres": ["Deep House"]})
    track_genres.save_evidence(db, "tr_802", "youtube", {"tags": ["house"]})
    # Строка листа без трека в каталоге не должна показываться чипом.
    track_genres.save_evidence(db, "tr_999", "deezer", {"genres": ["Tech House"]})

    result = await home.home_shelves(db, user_id(db), force=True, now=NOW)
    shelf = next(s for s in result["shelves"] if s["key"] == "genre:Electronic")
    expected_subgenres = [
        leaf
        for leaf in LEAVES
        if LEAF_TO_UMBRELLA.get(leaf) == "Electronic" and leaf in {"House", "Deep House"}
    ]
    assert expected_subgenres == ["House", "Deep House"]
    assert shelf["subgenres"] == expected_subgenres
    ids = [song["id"] for song in shelf["songs"]]
    assert "tr_801" in ids
    assert "tr_9999" not in ids, "чужой зонтик не попадает на полку"
    assert len(shelf["songs"]) <= home.GENRE_SHELF_MAX

    cached = await home.home_shelves(db, user_id(db), force=False, now=NOW)
    cached_shelf = next(s for s in cached["shelves"] if s["key"] == "genre:Electronic")
    assert cached_shelf["subgenres"] == expected_subgenres
    assert [song["id"] for song in cached_shelf["songs"]] == ids


async def test_genre_shelf_hides_subgenre_with_only_excluded_tracks(db, monkeypatch):
    from app import track_genres

    # Трек с листом уже отыгран/лайкнут — волна поджанра вернула бы пусто.
    seed_like(db, 811, 811, "Played Artist", "Played Song")
    track_genres.save_evidence(db, "tr_811", "youtube", {"tags": ["pop punk"]})
    routes = _all_genre_chart_routes()
    routes["/artist/811/albums"] = {"data": []}
    routes["/chart/116/tracks"] = {
        "data": [raw_track(812, 812, "Other Artist", "Other Song", 1)]
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await home.home_shelves(db, user_id(db), force=True, now=NOW)
    shelf = next(s for s in result["shelves"] if s["key"] == "genre:Rock & Alternative")
    assert "Pop Punk" not in shelf["subgenres"]


async def test_genre_shelf_chanson_without_deezer_chart_uses_artist_tops(db, monkeypatch):
    import json

    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO artist_genres(artist_id, genres, source, fetched_at) "
            "VALUES('27', ?, 'deezer', datetime('now'))",
            (json.dumps({"leaves": ["Chanson"], "umbrellas": ["Chanson"]}),),
        )
    routes = _all_genre_chart_routes()
    routes["/artist/27/albums"] = {"data": []}
    routes["/artist/27/top"] = {
        "data": [
            raw_track(401, 27, "Daft Punk", "Chanson One", 1),
            raw_track(402, 27, "Daft Punk", "Chanson Two", 2),
        ]
    }
    routes["/artist/27/related"] = {"data": []}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    shelves = (await home.home_shelves(db, user_id(db), force=True, now=NOW))["shelves"]
    chanson = next(s for s in shelves if s["key"] == "genre:Chanson")
    assert [s["id"] for s in chanson["songs"]] == ["tr_401", "tr_402"]


async def test_chart_shelves_come_from_snapshots_with_filters_and_order(db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    routes = _all_genre_chart_routes()
    routes["/artist/27/albums"] = {"data": []}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    _write_chart(
        db,
        "world",
        [
            _chart_card("101", "11", "World A", "Song A"),
            _chart_card("102", "12", "Muted B", "Song B"),
            _chart_card("103", "13", "World C", "Song C"),
        ],
    )
    _write_chart(
        db,
        "russia",
        [
            _chart_card("201", "21", "MACAN", "Без названия 2"),
            _chart_card("202", "22", "Other", "Другое"),
        ],
    )
    with connect(db) as conn:
        conn.execute("INSERT OR IGNORE INTO artists(id, name) VALUES('ar_11', 'World A')")
        conn.execute("INSERT OR IGNORE INTO albums(id, artist_id, name) VALUES('al_1010', 'ar_11', 'Album 1010')")
        conn.execute(
            "INSERT OR IGNORE INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES('tr_101', 'al_1010', 'ar_11', 'Song A', 200)"
        )
        conn.execute(
            "INSERT OR IGNORE INTO dislikes(user_id, track_id) VALUES(?, 'tr_101')",
            (user_id(db),),
        )
        conn.execute(
            "INSERT OR IGNORE INTO artist_prefs(user_id, artist_id, mode) VALUES(?, '12', 'mute')",
            (user_id(db),),
        )

    shelves = (await home.home_shelves(db, user_id(db), force=True, now=NOW))["shelves"]
    keys = [s["key"] for s in shelves]
    assert keys[-2:] == ["chart:world", "chart:russia"]
    world = next(s for s in shelves if s["key"] == "chart:world")
    assert [s["id"] for s in world["songs"]] == ["tr_103"]
    russia = next(s for s in shelves if s["key"] == "chart:russia")
    assert [s["id"] for s in russia["songs"]] == ["tr_201", "tr_202"]


async def test_chart_shelves_absent_when_snapshot_missing(db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    routes = _all_genre_chart_routes()
    routes["/artist/27/albums"] = {"data": []}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    shelves = (await home.home_shelves(db, user_id(db), force=True, now=NOW))["shelves"]
    assert all(s["kind"] != "chart" for s in shelves)


# --- «Музыка для работы» ----------------------------------------------------


def _work_playlist_routes() -> dict:
    return {
        f"/playlist/{home.WORK_PLAYLIST_ID}/tracks": {
            "data": [
                raw_track(7101, 701, "amies", "Come Find Me", 1),
                raw_track(7102, 701, "amies", "Second Wind", 2),
                raw_track(7103, 701, "amies", "Third Time", 3),
                raw_track(7104, 702, "Muted Artist", "Muted Song", 1),
                raw_track(7105, 703, "Disliked Artist", "Disliked Song", 1),
                raw_track(7106, 704, "Good Artist", "Good One", 1),
                raw_track(7107, 705, "Liked Artist", "Liked Song", 1),
                raw_track(7108, 706, "Feat Artist", "Vocal Song (feat. Singer)", 1),
                {**raw_track(7109, 707, "Explicit Artist", "Explicit One", 1), "explicit_lyrics": True},
            ]
        }
    }


def test_instrumental_filter_rejects_explicit_and_vocal_markers():
    assert home.is_instrumental_track(raw_track(1, 1, "A", "Calm Loop", 1))
    assert not home.is_instrumental_track(
        {**raw_track(2, 1, "A", "Calm Loop", 1), "explicit_lyrics": True}
    )
    assert not home.is_instrumental_track(raw_track(3, 1, "A", "Song (feat. Singer)", 1))
    assert not home.is_instrumental_track(
        {**raw_track(4, 1, "A", "Song", 1), "title_version": "Vocal Version"}
    )
    assert not home.is_instrumental_track(raw_track(5, 1, "A", "Acapella Take", 1))


def test_rotate_work_pool_rotates_daily_and_caps_window():
    tracks = [{"id": i} for i in range(100)]
    day1 = home.rotate_work_pool(tracks, datetime(2026, 12, 19).date(), pool=10)
    day2 = home.rotate_work_pool(tracks, datetime(2026, 12, 20).date(), pool=10)
    assert len(day1) == len(day2) == 10
    assert day1 != day2
    assert [(day2[i]["id"] - day1[i]["id"]) % 100 for i in range(10)] == [20] * 10
    # Короткий список не падает и отдаётся целиком.
    assert [t["id"] for t in home.rotate_work_pool(tracks[:2], datetime(2026, 12, 19).date())] == [
        0,
        1,
    ]
    assert home.rotate_work_pool([], datetime(2026, 12, 19).date()) == []


async def test_work_shelf_from_lofi_playlist_filters_and_persists(db, monkeypatch):
    seed_like(db, 555, 705, "Liked Artist", "Liked Song")
    seed_mute(db, "702")
    with connect(db) as conn:
        conn.execute("INSERT OR IGNORE INTO artists(id, name) VALUES('ar_703', 'Disliked Artist')")
        conn.execute(
            "INSERT OR IGNORE INTO albums(id, artist_id, name) VALUES('al_7105', 'ar_703', 'x')"
        )
        conn.execute(
            "INSERT OR IGNORE INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES('tr_7105', 'al_7105', 'ar_703', 'Disliked Song', 200)"
        )
        conn.execute(
            "INSERT OR IGNORE INTO dislikes(user_id, track_id) VALUES(?, 'tr_7105')",
            (user_id(db),),
        )
    routes = _all_genre_chart_routes()
    routes["/artist/27/albums"] = {"data": []}
    routes.update(_work_playlist_routes())
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    shelves = (await home.home_shelves(db, user_id(db), force=True, now=NOW))["shelves"]
    assert all(s["key"] != "new_releases" for s in shelves)
    shelf = next(s for s in shelves if s["key"] == "mood:work")
    assert shelf["kind"] == "mood" and shelf["genre"] is None
    assert shelf["title"] == "Музыка для работы"
    ids = [s["id"] for s in shelf["songs"]]
    # 7104 заглушен, 7105 дизлайк, 7107 уже лайкнут, 7108/7109 со словами;
    # с артиста 701 — не больше двух треков, и порядок зависит от дневного окна.
    assert all(x not in ids for x in ("tr_7104", "tr_7105", "tr_7107", "tr_7108", "tr_7109"))
    assert "tr_7106" in ids
    assert len(ids) == 3
    assert len([x for x in ids if x in ("tr_7101", "tr_7102", "tr_7103")]) == 2
    artist_ids = [s["artistId"] for s in shelf["songs"]]
    assert all(artist_ids[i] != artist_ids[i + 1] for i in range(len(artist_ids) - 1))
    with connect(db) as conn:
        for song_id in ids:
            assert conn.execute("SELECT 1 FROM tracks WHERE id = ?", (song_id,)).fetchone()


async def test_work_shelf_falls_back_to_search_when_playlist_fails(db, monkeypatch):
    routes = _all_genre_chart_routes()
    routes["/artist/27/albums"] = {"data": []}
    routes["/search"] = {
        "data": [raw_track(7201, 721, "Chillhop Artist", "Study Loop", 1)]
    }
    calls: list[str] = []
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes, calls))
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")

    shelves = (await home.home_shelves(db, user_id(db), force=True, now=NOW))["shelves"]
    shelf = next(s for s in shelves if s["key"] == "mood:work")
    assert [s["id"] for s in shelf["songs"]] == ["tr_7201"]
    assert f"/playlist/{home.WORK_PLAYLIST_ID}/tracks" in calls
    assert "/search" in calls


async def test_work_shelf_absent_when_playlist_and_search_fail(db, monkeypatch):
    seed_like(db, 555, 27, "Daft Punk", "Liked Song")
    routes = _all_genre_chart_routes()
    routes["/artist/27/albums"] = {"data": []}
    routes[f"/playlist/{home.WORK_PLAYLIST_ID}/tracks"] = catalog.CatalogError("boom")
    routes["/search"] = catalog.CatalogError("boom")
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    shelves = (await home.home_shelves(db, user_id(db), force=True, now=NOW))["shelves"]
    assert all(s["key"] != "mood:work" for s in shelves)
    assert any(s["kind"] == "genre" for s in shelves)
