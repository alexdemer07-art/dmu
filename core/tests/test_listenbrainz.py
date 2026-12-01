"""Похожие артисты: имя → MusicBrainz → ListenBrainz, с кэшем и без падений.

Сеть подменяется на уровне `_get_json`: модуль проверяется целиком, а спать
по-настоящему тест не должен — `_wait` тоже подменён.
"""

from __future__ import annotations

import pytest

from app import listenbrainz
from app.db import init_db

pytestmark = pytest.mark.anyio


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "dmu.db"
    init_db(path)
    return path


@pytest.fixture(autouse=True)
def sleeper(monkeypatch):
    """Никакого настоящего сна и чистая история запросов на каждый тест."""
    pauses: list[float] = []

    async def fake_wait(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(listenbrainz, "_wait", fake_wait)
    monkeypatch.setattr(listenbrainz, "_last_call", 0.0)
    monkeypatch.setattr(listenbrainz, "MIN_INTERVAL", 1.0)
    return pauses


@pytest.fixture()
def calls(monkeypatch):
    """Подменяет HTTP и записывает, куда именно ходили."""
    seen: list[tuple[str, dict]] = []
    state = {"search": None, "similar": None}

    async def handler(url, params):
        seen.append((url, params))
        return state["search"] if url.endswith("/artist") else state["similar"]

    monkeypatch.setattr(listenbrainz, "_get_json", handler)
    return {"state": state, "seen": seen}


def one_artist(mbid: str = "abc", name: str = "Kino", score: int = 100) -> dict:
    return {"artists": [{"id": mbid, "name": name, "score": score}]}


async def test_mbid_is_found_and_remembered(db, calls):
    calls["state"]["search"] = one_artist()

    assert await listenbrainz.artist_mbid(db, "Kino") == "abc"
    assert await listenbrainz.artist_mbid(db, "Kino") == "abc"
    assert len(calls["seen"]) == 1, "второй раз MusicBrainz не дёргаем"


async def test_unknown_artist_is_cached_as_missing(db, calls):
    calls["state"]["search"] = {"artists": []}

    assert await listenbrainz.artist_mbid(db, "TroyBoi") is None
    assert await listenbrainz.artist_mbid(db, "TroyBoi") is None
    assert len(calls["seen"]) == 1, "промах тоже ответ, второй раз не ищем"


async def test_exact_name_beats_a_higher_scoring_namesake(db, calls):
    calls["state"]["search"] = {
        "artists": [
            {"id": "wrong", "name": "Kino", "score": 100},
            {"id": "right", "name": "Кино", "score": 80},
        ]
    }

    assert await listenbrainz.artist_mbid(db, "Кино") == "right"


async def test_low_confidence_without_exact_name_is_rejected(db, calls):
    calls["state"]["search"] = {"artists": [{"id": "maybe", "name": "Kino (2)", "score": 70}]}

    assert await listenbrainz.artist_mbid(db, "Кино") is None


async def test_similar_artists_sorted_and_cleaned(db, calls):
    calls["state"]["search"] = one_artist("ref", "Korol")
    calls["state"]["similar"] = [
        {"artist_mbid": "x", "name": "Bio", "score": 100},
        {"artist_mbid": "x", "name": "Дубль", "score": 999},
        {"artist_mbid": "ref", "name": "Сам себя", "score": 1000},
        {"artist_mbid": "y", "name": "Aria", "score": 500},
    ]

    items = await listenbrainz.similar_artists(db, "Korol", 5)

    assert [item["id"] for item in items] == ["y", "x"]
    assert items[0]["name"] == "Aria"


async def test_similar_is_cached_for_a_day(db, calls):
    calls["state"]["search"] = one_artist("ref", "Korol")
    calls["state"]["similar"] = [{"artist_mbid": "y", "name": "Aria", "score": 500}]

    first = await listenbrainz.similar_artists(db, "Korol")
    second = await listenbrainz.similar_artists(db, "Korol")

    assert first == second
    assert len(calls["seen"]) == 2, "один поиск имени и один запрос похожих"


async def test_service_failure_means_no_similar_not_a_crash(db, calls):
    calls["state"]["search"] = one_artist("ref", "Korol")
    calls["state"]["similar"] = None

    assert await listenbrainz.similar_artists(db, "Korol") == []


async def test_musicbrainz_junk_is_not_cached_as_missing(db, calls):
    """Мусор вместо ответа — это сбой, а не «артиста нет»: кэшировать нельзя."""
    calls["state"]["search"] = ["не объект"]

    assert await listenbrainz.artist_mbid(db, "Kino") is None
    assert await listenbrainz.artist_mbid(db, "Kino") is None
    assert len(calls["seen"]) == 2, "сбой не запоминаем: попробуем снова"


async def test_unknown_artist_does_not_ask_listenbrainz(db, calls):
    calls["state"]["search"] = {"artists": []}
    calls["state"]["similar"] = []

    assert await listenbrainz.similar_artists(db, "TroyBoi") == []
    assert len(calls["seen"]) == 1, "похожих спрашивать не у кого"


async def test_musicbrainz_is_throttled(db, calls, sleeper):
    calls["state"]["search"] = {"artists": []}

    await listenbrainz.artist_mbid(db, "One")
    await listenbrainz.artist_mbid(db, "Two")

    assert sleeper, "второй запрос обязан подождать"
    assert all(0 < pause <= listenbrainz.MIN_INTERVAL for pause in sleeper)
