"""Станции-волны: «Музыка для работы» не заканчивается после первого куска."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import catalog, stations, wave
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


def user_id(db) -> str:
    with connect(db) as conn:
        return conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]


def raw_track(track_id: int, artist_id: int, artist: str, title: str) -> dict:
    return {
        "id": track_id,
        "title": title,
        "title_short": title,
        "duration": 180,
        "explicit_lyrics": False,
        "preview": None,
        "artist": {"id": artist_id, "name": artist},
    }


def pool(count: int = 25) -> list[dict]:
    return [
        raw_track(1000 + i, 200 + (i // 2), f"Lofi {i // 2}", f"Loop {i}")
        for i in range(count)
    ]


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


def test_select_station_tracks_filters_and_wraps_when_queue_covers_pool():
    items = pool(25)
    disliked = {"tr_1000"}
    muted = {"200"}  # Lofi 0 (треки 1000, 1001) — заглушён целиком
    first = stations.select_station_tracks(
        items, limit=5, disliked=disliked, muted=muted
    )
    assert [t["id"] for t in first] == [1002, 1003, 1004, 1005, 1006]
    assert all(t["id"] not in (1000, 1001) for t in first)

    second = stations.select_station_tracks(
        items,
        limit=5,
        exclude_ids=[t["id"] for t in first],
        disliked=disliked,
        muted=muted,
    )
    assert [t["id"] for t in second] == [1007, 1008, 1009, 1010, 1011]
    assert not set(t["id"] for t in first) & set(t["id"] for t in second)

    # Когда очередь уже содержит весь пул, станция идёт по кругу, а не молчит.
    all_ids = [t["id"] for t in items[2:]]
    wrapped = stations.select_station_tracks(
        items,
        limit=4,
        exclude_ids=all_ids,
        disliked=disliked,
        muted=muted,
    )
    assert [t["id"] for t in wrapped] == [1002, 1003, 1004, 1005]
    # Повторы внутри одного куска не дублируются.
    no_dupes = stations.select_station_tracks(
        items[2:4], limit=5, disliked=disliked, muted=muted
    )
    assert len(no_dupes) == 5
    assert [t["id"] for t in no_dupes] == [1002, 1003, 1002, 1003, 1002]


async def test_station_pool_falls_back_to_search_and_reports_double_failure(
    db, monkeypatch
):
    routes = {
        "/search": {"data": pool(3)},
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    found = await stations.station_pool(db, stations.STATION_WORK)
    assert [t["id"] for t in found] == [1000, 1001, 1002]

    broken_routes = {
        f"/playlist/{stations.WORK_PLAYLIST_ID}/tracks": catalog.CatalogError("boom"),
        "/search": catalog.CatalogError("boom"),
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(broken_routes))
    with pytest.raises(catalog.CatalogError):
        await stations.station_pool(db, stations.STATION_WORK)


async def test_station_wave_endless_chunks_to_same_context(db, monkeypatch):
    routes = {f"/playlist/{stations.WORK_PLAYLIST_ID}/tracks": {"data": pool(25)}}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    seen: list[str] = []
    for _ in range(6):
        result = await wave.wave_for_user(
            db,
            user_id(db),
            limit=5,
            station=stations.STATION_WORK,
            exclude_ids=seen,
        )
        assert result["seed"]["mode"] == "station"
        assert result["seed"]["station"] == stations.STATION_WORK
        assert len(result["tracks"]) == 5
        seen.extend(t["id"] for t in result["tracks"])
    # 6 кусков по 5 при пуле 25: один проход и заворот по кругу, не пустота.
    assert len(seen) == 30
    assert len(set(seen)) == 25


async def test_station_wave_rejects_unknown_station(db, monkeypatch):
    monkeypatch.setattr(catalog, "deezer", fake_deezer({}))
    with pytest.raises(catalog.CatalogError):
        await wave.wave_for_user(db, user_id(db), limit=5, station="nope")


async def test_rest_wave_station_persists_tracks(client, db, monkeypatch):
    routes = {f"/playlist/{stations.WORK_PLAYLIST_ID}/tracks": {"data": pool(4)}}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    body = client.get(
        "/rest/wave", params={**auth(), "station": "work", "count": 3}
    ).json()
    response = body["subsonic-response"]
    assert response["status"] == "ok"
    songs = response["wave"]["song"]
    assert [song["id"] for song in songs] == ["tr_1000", "tr_1001", "tr_1002"]
    assert response["wave"]["seed"]["mode"] == "station"
    with connect(db) as conn:
        for song in songs:
            assert conn.execute(
                "SELECT 1 FROM tracks WHERE id = ?", (song["id"],)
            ).fetchone()


async def test_api_wave_station_returns_tracks(client, db, monkeypatch):
    routes = {f"/playlist/{stations.WORK_PLAYLIST_ID}/tracks": {"data": pool(4)}}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    body = client.get("/api/wave", params={**auth(), "station": "work", "limit": 3}).json()
    assert body["seed"]["mode"] == "station"
    assert [track["id"] for track in body["tracks"]] == ["1000", "1001", "1002"]
