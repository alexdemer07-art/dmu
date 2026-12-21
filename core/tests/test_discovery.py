"""Discovery этапа B: YouTube Mix/поиск → имена → Deezer → кэш."""

from __future__ import annotations

import json

import pytest

from app import catalog, discovery
from app.db import connect, init_db

pytestmark = pytest.mark.anyio


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "dmu.db"
    init_db(path)
    return path


def raw_deezer(track_id: int, artist_id: int, artist: str, title: str) -> dict:
    return {
        "id": str(track_id),
        "title": title,
        "title_short": title,
        "duration": 200,
        "explicit_lyrics": False,
        "preview": None,
        "artist": {"id": str(artist_id), "name": artist},
        "album": {"id": str(track_id * 10), "title": "Album"},
    }


def test_run_flat_accepts_partial_json_with_nonzero_exit(monkeypatch):
    payload = {
        "entries": [
            {"id": "dead", "title": None},
            {"id": "ok1", "title": "Artist - Song", "uploader": "Artist"},
        ]
    }

    class Partial:
        returncode = 1
        stdout = json.dumps(payload)
        stderr = "ERROR: [youtube] dead: unavailable"

    monkeypatch.setattr(discovery.subprocess, "run", lambda *a, **k: Partial())
    entries = discovery._run_flat("ytsearch1:Artist Song")
    assert entries == payload["entries"]


def test_parse_names_splits_title_cleans_topic_and_dedupes():
    entries = [
        {"title": "Artist - Song (Official Video)", "uploader": "Artist - Topic", "id": "a"},
        {"title": "Another – Track", "id": "b"},
        {"title": "No artist here", "id": "c"},
        {"artist": "Real Artist", "track": "Real Song", "id": "d"},
        {"title": "Song (Audio)", "uploader": "Topic Artist - Topic", "id": "e"},
        {"title": "Artist - Song", "id": "dup"},
    ]
    names = discovery.parse_names(entries)
    assert names == [
        {"artist": "Artist", "title": "Song"},
        {"artist": "Another", "title": "Track"},
        {"artist": "Real Artist", "title": "Real Song"},
        {"artist": "Topic Artist", "title": "Song"},
    ]


def test_pick_deezer_track_requires_exact_artist_and_title():
    entries = [
        raw_deezer(1, 10, "Other Artist", "Song"),
        raw_deezer(2, 20, "Artist", "Song"),
        raw_deezer(3, 20, "Artist", "Other Song"),
    ]
    picked = discovery.pick_deezer_track(entries, "Artist", "Song")
    assert picked is not None and picked["id"] == "2"
    assert discovery.pick_deezer_track(entries, "Nobody", "Song") is None
    assert discovery.pick_deezer_track("junk", "Artist", "Song") is None


async def test_search_tag_caches_names_without_second_network_call(db, monkeypatch):
    calls: list[str] = []

    def fake_run(target, **kwargs):
        calls.append(target)
        return [{"title": "Artist - Song", "uploader": "Channel", "id": "v1"}]

    monkeypatch.setattr(discovery, "_run_flat", fake_run)

    first = await discovery.search_tag(db, "Deep House")
    second = await discovery.search_tag(db, "Deep House")

    assert first == [{"artist": "Artist", "title": "Song"}]
    assert second == first
    assert len(calls) == 1
    assert "Deep House mix" in calls[0]
    assert len(calls[0]) > 0
    assert catalog.cache_get(
        db, discovery._tag_key("Deep House"), ttl=discovery.DISCOVERY_TTL
    ) is not None


async def test_related_for_track_uses_stored_video_id_and_caches_mix(db, monkeypatch):
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO track_sources(track_id, provider, ref, payload) "
            "VALUES('tr_1', 'youtube', 'vid1', '{}')"
        )
        conn.execute(
            "INSERT INTO track_sources(track_id, provider, ref, payload) "
            "VALUES('tr_2', 'youtube', 'vid2', '{}')"
        )
        conn.execute(
            "INSERT INTO track_sources(track_id, provider, ref, payload) "
            "VALUES('tr_3', 'youtube', 'vid3', '{}')"
        )
    calls: list[str] = []

    def fake_run(target, **kwargs):
        calls.append(target)
        return [{"title": "Mix Artist - Mix Song", "uploader": "Mix Artist", "id": "m1"}]

    monkeypatch.setattr(discovery, "_run_flat", fake_run)
    first = await discovery.related_for_track(db, "tr_1")
    second = await discovery.related_for_track(db, "tr_1")
    assert first == [{"artist": "Mix Artist", "title": "Mix Song"}]
    assert second == first
    assert len(calls) == 1
    assert "list=RDvid1" in calls[0]

    # Битый ответ не кэшируем как пустой факт: повторный вызов снова пробует.
    broken_calls: list[str] = []

    def broken_run(target, **kwargs):
        broken_calls.append(target)
        return None

    monkeypatch.setattr(discovery, "_run_flat", broken_run)
    assert await discovery.related_for_track(db, "tr_2") == []
    assert await discovery.related_for_track(db, "tr_2") == []
    assert len(broken_calls) == 2

    # Пустой валидный ответ кэшируется.
    empty_calls: list[str] = []

    def empty_run(target, **kwargs):
        empty_calls.append(target)
        return []

    monkeypatch.setattr(discovery, "_run_flat", empty_run)
    assert await discovery.related_for_track(db, "tr_3") == []
    assert await discovery.related_for_track(db, "tr_3") == []
    assert len(empty_calls) == 1


async def test_resolve_names_uses_exact_deezer_search_and_survives_errors(db, monkeypatch):
    calls: list[tuple[str, dict]] = []

    async def fake_deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        calls.append((path, dict(params or {})))
        if params.get("q") == "Artist Song":
            return {
                "data": [
                    raw_deezer(1, 10, "Wrong Artist", "Song"),
                    raw_deezer(2, 20, "Artist", "Song"),
                ]
            }
        if params.get("q") == "Broken Search":
            raise catalog.CatalogError("deezer down")
        return {"data": []}

    monkeypatch.setattr(catalog, "deezer", fake_deezer)
    out = await discovery.resolve_names(
        db,
        [
            {"artist": "Artist", "title": "Song"},
            {"artist": "Nobody", "title": "None"},
            {"artist": "Broken", "title": "Search"},
        ],
    )
    assert [item["id"] for item in out] == ["2"]
    assert all(path == "/search" for path, _ in calls)


async def test_warm_tag_and_cached_tracks_skip_network_after_warm(db, monkeypatch):
    run_calls: list[str] = []

    def fake_run(target, **kwargs):
        run_calls.append(target)
        return [{"title": "Artist - Song", "uploader": "Artist", "id": "v1"}]

    async def fake_deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        return {"data": [raw_deezer(77, 7, "Artist", "Song")]}

    monkeypatch.setattr(discovery, "_run_flat", fake_run)
    monkeypatch.setattr(catalog, "deezer", fake_deezer)

    first = await discovery.warm_tag(db, "Phonk")
    second = await discovery.warm_tag(db, "Phonk")

    assert [item["id"] for item in first] == ["77"]
    assert second == first
    assert len(run_calls) == 1
    cached = discovery.cached_tag_tracks(db, "Phonk")
    assert cached is not None and cached[0]["id"] == "77"


async def test_warm_for_track_caches_mix_tracks_by_video_id(db, monkeypatch):
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO track_sources(track_id, provider, ref, payload) "
            "VALUES('tr_1', 'youtube', 'vid1', '{}')"
        )
    run_calls: list[str] = []

    def fake_run(target, **kwargs):
        run_calls.append(target)
        return [{"title": "Mix Artist - Mix Song", "uploader": "Mix Artist", "id": "m1"}]

    async def fake_deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        return {"data": [raw_deezer(88, 8, "Mix Artist", "Mix Song")]}

    monkeypatch.setattr(discovery, "_run_flat", fake_run)
    monkeypatch.setattr(catalog, "deezer", fake_deezer)

    first = await discovery.warm_for_track(db, "tr_1")
    second = await discovery.warm_for_track(db, "tr_1")
    assert [item["id"] for item in first] == ["88"]
    assert second == first
    assert len(run_calls) == 1
    cached = discovery.cached_mix_tracks(db, "tr_1")
    assert cached is not None and cached[0]["id"] == "88"
    assert discovery.cached_mix_tracks(db, "tr_missing") is None
