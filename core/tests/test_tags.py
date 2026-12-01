"""Метки жанров: догрузка фоном, кэш в базе, сбой не запоминается.

Метки — не скелет подбора (их находят у 58% артистов), а усилитель и объяснение.
Поэтому модуль обязан работать без них и не тратить чужие лимиты зря.
"""

from __future__ import annotations

import json

import pytest

from app import listenbrainz
from app.db import connect, init_db

pytestmark = pytest.mark.anyio


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "dmu.db"
    init_db(path)
    with connect(path) as conn:
        conn.execute("INSERT INTO users(id, username, role) VALUES('u_1', 'demer', 'owner')")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Band One')")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_2', 'Band Two')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) VALUES('tr_1', 'ar_1', 'One', 200)"
        )
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) VALUES('tr_2', 'ar_2', 'Two', 200)"
        )
    return path


@pytest.fixture(autouse=True)
def sleeper(monkeypatch):
    async def fake_wait(seconds: float) -> None:
        return None

    monkeypatch.setattr(listenbrainz, "_wait", fake_wait)
    monkeypatch.setattr(listenbrainz, "_last_call", 0.0)
    monkeypatch.setattr(listenbrainz, "MIN_INTERVAL", 0.0)


@pytest.fixture()
def http(monkeypatch):
    seen: list[str] = []
    state = {"search": {"artists": [{"id": "mbid-1", "name": "Band One", "score": 100}]}, "tags": None}

    async def handler(url, params):
        seen.append(url)
        if url.endswith("/artist"):
            return state["search"]
        return state["tags"]

    monkeypatch.setattr(listenbrainz, "_get_json", handler)
    return {"state": state, "seen": seen}


def stored(db) -> dict[str, list[str]]:
    with connect(db) as conn:
        return {
            row["artist_id"]: json.loads(row["tags"])
            for row in conn.execute("SELECT artist_id, tags FROM artist_tags")
        }


async def test_tags_are_fetched_and_remembered(db, http):
    http["state"]["tags"] = {"tags": [{"name": "rock", "count": 5}, {"name": "punk", "count": 2}]}

    tags = await listenbrainz.artist_tags(db, "ar_1", "Band One")
    again = await listenbrainz.artist_tags(db, "ar_1", "Band One")

    assert tags == ["rock", "punk"]
    assert again == tags
    assert len(http["seen"]) == 2, "поиск имени + один запрос меток, второй раз — из базы"


async def test_tags_are_sorted_by_popularity_and_capped(db, http):
    http["state"]["tags"] = {
        "tags": [{"name": "tag%d" % index, "count": index} for index in range(listenbrainz.MAX_TAGS + 5)]
    }

    tags = await listenbrainz.artist_tags(db, "ar_1", "Band One")

    assert len(tags) == listenbrainz.MAX_TAGS
    assert tags[0] == "tag%d" % (listenbrainz.MAX_TAGS + 4), "самая частая метка первая"


async def test_artist_without_tags_is_remembered_as_empty(db, http):
    http["state"]["tags"] = {"tags": []}

    assert await listenbrainz.artist_tags(db, "ar_1", "Band One") == []
    assert await listenbrainz.artist_tags(db, "ar_1", "Band One") == []

    assert stored(db) == {"ar_1": []}
    assert len(http["seen"]) == 2, "пустой ответ тоже ответ, второй раз не спрашиваем"


async def test_failure_is_not_remembered(db, http):
    """Сбой сети не должен навсегда оставить артиста без меток."""
    http["state"]["tags"] = None

    assert await listenbrainz.artist_tags(db, "ar_1", "Band One") == []
    assert stored(db) == {}

    http["state"]["tags"] = {"tags": [{"name": "rock", "count": 1}]}
    assert await listenbrainz.artist_tags(db, "ar_1", "Band One") == ["rock"]


async def test_unknown_artist_is_remembered_as_empty(db, http):
    http["state"]["search"] = {"artists": []}

    assert await listenbrainz.artist_tags(db, "ar_1", "Nobody") == []
    assert stored(db) == {"ar_1": []}


async def test_resolve_missing_takes_unresolved_and_respects_limit(db, http):
    http["state"]["tags"] = {"tags": [{"name": "rock", "count": 1}]}

    done = await listenbrainz.resolve_missing(db, limit=1)
    assert done == 1

    done = await listenbrainz.resolve_missing(db, limit=5)
    assert done == 1, "второй прогон добирает оставшегося"

    assert set(stored(db)) == {"ar_1", "ar_2"}
    assert await listenbrainz.resolve_missing(db, limit=5) == 0


async def test_resolve_missing_prefers_the_most_liked_artist(db, http):
    http["state"]["tags"] = {"tags": []}
    with connect(db) as conn:
        conn.execute("INSERT INTO likes(user_id, track_id) VALUES('u_1', 'tr_2')")

    await listenbrainz.resolve_missing(db, limit=1)

    assert list(stored(db)) == ["ar_2"], "сначала тот, кого человек лайкал"


async def test_one_broken_artist_does_not_stop_the_batch(db, http, monkeypatch):
    http["state"]["tags"] = {"tags": []}
    original = listenbrainz.artist_tags
    calls = {"n": 0}

    async def flaky(db_path, artist_id, name):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        return await original(db_path, artist_id, name)

    monkeypatch.setattr(listenbrainz, "artist_tags", flaky)

    assert await listenbrainz.resolve_missing(db, limit=2) == 2
    assert len(stored(db)) == 1, "второй артист всё равно получил метки"
