"""Жанры артистов: справочник Demer, нормализация и кэш `artist_genres`.

Сеть подменяется на границах: `catalog.deezer` для Deezer и `_get_json` для
MusicBrainz. Проверяем то, что важно волне: широкий жанр Deezer — только
зонтик, конкретный MusicBrainz — лист, MusicBrainz не блокирует вызов, а
ошибки внешних сервисов не роняют резолв.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app import catalog, genres, listenbrainz
from app.db import connect, init_db

pytestmark = pytest.mark.anyio


@pytest.fixture()
def db(tmp_path) -> Path:
    path = tmp_path / "dmu.db"
    init_db(path)
    return path


@pytest.fixture(autouse=True)
def sleeper(monkeypatch):
    async def fake_wait(seconds: float) -> None:
        return None

    monkeypatch.setattr(listenbrainz, "_wait", fake_wait)
    monkeypatch.setattr(listenbrainz, "_last_call", 0.0)
    monkeypatch.setattr(listenbrainz, "MIN_INTERVAL", 0.0)


@pytest.fixture(autouse=True)
def scheduled(monkeypatch):
    """Фоновые догрузки не должны реально ходить в сеть в тестах."""
    coros: list = []

    def fake_schedule(coro):
        coros.append(coro)
        return None

    monkeypatch.setattr(genres, "_schedule", fake_schedule)
    yield coros
    for coro in coros:
        try:
            coro.close()
        except RuntimeError:
            pass


def stored(db: Path, artist_id: str) -> dict:
    with connect(db) as conn:
        row = conn.execute(
            "SELECT genres, source, fetched_at FROM artist_genres WHERE artist_id = ?",
            (artist_id,),
        ).fetchone()
    if row is None:
        return {}
    return {
        "genres": json.loads(row["genres"]),
        "source": row["source"],
        "fetched_at": row["fetched_at"],
    }


def deezer_fake(albums: dict[str, dict | Exception], details: dict[str, dict | Exception]):
    calls: list[str] = []

    async def fake(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        calls.append(path)
        if path in albums:
            payload = albums[path]
        elif path in details:
            payload = details[path]
        else:
            raise catalog.CatalogError(f"unexpected {path}")
        if isinstance(payload, Exception):
            raise payload
        return payload

    return fake, calls


def test_taxonomy_has_30_leaves_and_9_umbrellas():
    assert len(genres.LEAVES) == 30
    assert len(genres.UMBRELLAS) == 9
    assert set(genres.LEAF_TO_UMBRELLA) == set(genres.LEAVES)
    assert set(genres.LEAF_TO_UMBRELLA.values()) <= set(genres.UMBRELLAS)


def test_normalize_musicbrainz_aliases_and_noise():
    rock = genres.normalize(["Russian Rock"])
    assert rock["leaves"] == ["Rock"]
    assert rock["umbrellas"] == ["Rock & Alternative"]

    mix = genres.normalize(["хип-хоп", "Deep House", "phonk", "seen live"])
    assert set(mix["leaves"]) == {"Hip-Hop / Rap", "Deep House", "Phonk"}
    assert set(mix["umbrellas"]) == {"Hip-Hop & R&B", "Electronic"}

    noise = genres.normalize(["Films/Games", "Kids", "female vocalists", "World"])
    assert noise == {"leaves": [], "umbrellas": []}


def test_normalize_youtube_aliases_and_noise():
    """YouTube-теги: только словарь Demer, целые токены/фразы, шум мимо."""
    result = genres.normalize(
        ["Deep House", "official video", "shorts", "2026", "music"],
        source="youtube",
    )
    assert result["leaves"] == ["Deep House"]
    assert result["umbrellas"] == ["Electronic"]

    russian = genres.normalize(["рэп", "хип-хоп", "шансон"], source="youtube")
    assert set(russian["leaves"]) == {"Hip-Hop / Rap", "Chanson"}
    assert set(russian["umbrellas"]) == {"Hip-Hop & R&B", "Chanson"}

    unknown = genres.normalize(
        ["some random vlog", "popular", "trap music"], source="youtube"
    )
    # `popular` не содержит целого токена `pop`; `trap music` — Trap по правилу.
    assert unknown["leaves"] == ["Trap"]
    assert unknown["umbrellas"] == ["Hip-Hop & R&B"]

    assert genres.normalize(["unrelated tag"], source="youtube") == {
        "leaves": [],
        "umbrellas": [],
    }


def test_source_weights_priority_and_validation():
    assert genres.SOURCE_WEIGHTS == {
        "deezer": 1.0,
        "youtube": 0.4,
        "musicbrainz": 0.2,
    }
    assert (
        genres.SOURCE_WEIGHTS["deezer"]
        > genres.SOURCE_WEIGHTS["youtube"]
        > genres.SOURCE_WEIGHTS["musicbrainz"]
    )
    with pytest.raises(ValueError):
        genres.normalize(["Rock"], source="some-forum")


def test_normalize_deezer_broad_genres_are_umbrellas_only():
    broad = genres.normalize(
        ["Rock", "Pop", "Dance", "Rap/Hip Hop", "R&B", "Soul & Funk"],
        source="deezer",
    )
    assert broad["leaves"] == []
    assert set(broad["umbrellas"]) == {
        "Rock & Alternative",
        "Pop",
        "Electronic",
        "Hip-Hop & R&B",
    }

    specific = genres.normalize(["Indie Rock", "Metal", "Classical"], source="deezer")
    assert specific["leaves"] == [
        "Indie Rock / Alternative",
        "Metal",
        "Classical / Opera",
    ]
    assert set(specific["umbrellas"]) == {
        "Rock & Alternative",
        "Jazz & Classical",
    }


async def test_artist_genres_prefers_deezer_and_caches(db, monkeypatch):
    fake, calls = deezer_fake(
        {
            "/artist/27/albums": {"data": [{"id": 101}, {"id": 102}]},
        },
        {
            "/album/101": {"genres": {"data": [{"name": "Rock"}, {"name": "Indie Rock"}]}},
            "/album/102": {"genres": {"data": [{"name": "Electronic"}]}},
        },
    )
    monkeypatch.setattr(catalog, "deezer", fake)

    first = await genres.artist_genres(db, "27", "Daft Punk")
    assert first == {
        "leaves": ["Indie Rock / Alternative"],
        "umbrellas": ["Electronic", "Rock & Alternative"],
    }
    assert stored(db, "27")["source"] == "deezer"

    second = await genres.artist_genres(db, "27", "Daft Punk")
    assert second == first
    assert len(calls) == 3, "второй вызов — из базы, без новых запросов"


async def test_populated_deezer_cache_expires_after_ttl(db, monkeypatch):
    fake, calls = deezer_fake(
        {"/artist/34/albums": {"data": [{"id": 501}]}},
        {"/album/501": {"genres": {"data": [{"name": "Rock"}]}}},
    )
    monkeypatch.setattr(catalog, "deezer", fake)

    await genres.artist_genres(db, "34", "Band TTL")
    assert len(calls) == 2

    with connect(db) as conn:
        conn.execute(
            "UPDATE artist_genres SET fetched_at = datetime('now', '-31 days') "
            "WHERE artist_id = '34'"
        )

    await genres.artist_genres(db, "34", "Band TTL")
    assert len(calls) == 4, "просроченный кэш резолвится заново"


async def test_empty_deezer_uses_cached_musicbrainz_genres(db, monkeypatch, scheduled):
    async def handler(url, params):
        if url.endswith("/artist"):
            return {"artists": [{"id": "mbid-1", "name": "Band MB", "score": 100}]}
        return {
            "genres": [
                {"name": "house", "count": 3},
                {"name": "deep house", "count": 5},
            ]
        }

    monkeypatch.setattr(listenbrainz, "_get_json", handler)
    assert await listenbrainz.artist_genres(db, "Band MB") == ["deep house", "house"]
    assert listenbrainz.cached_artist_genres(db, "Band MB") == ["deep house", "house"]

    fake, calls = deezer_fake(
        {"/artist/31/albums": {"data": [{"id": 201}]}},
        {"/album/201": {"genres": {"data": []}}},
    )
    monkeypatch.setattr(catalog, "deezer", fake)

    result = await genres.artist_genres(db, "31", "Band MB")

    assert result == {"leaves": ["House", "Deep House"], "umbrellas": ["Electronic"]}
    assert stored(db, "31")["source"] == "musicbrainz"
    assert len(calls) == 2
    assert scheduled == [], "кэш MusicBrainz уже есть — фон не нужен"


async def test_no_mb_cache_returns_tags_and_schedules_background(db, monkeypatch, scheduled):
    with connect(db) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_32', 'Band Tags')")
        conn.execute(
            "INSERT INTO artist_tags(artist_id, tags) VALUES('ar_32', ?)",
            (json.dumps(["russian rock"]),),
        )
    fake, _ = deezer_fake(
        {"/artist/32/albums": catalog.CatalogError("deezer down")},
        {},
    )
    monkeypatch.setattr(catalog, "deezer", fake)

    result = await genres.artist_genres(db, "32", "Band Tags")

    assert result == {"leaves": ["Rock"], "umbrellas": ["Rock & Alternative"]}
    assert stored(db, "32")["source"] == "tags"
    assert len(scheduled) == 1, "MusicBrainz-догрузка ушла в фон"

    coro = scheduled.pop()

    async def fake_mb_genres(db_path, name):
        assert name == "Band Tags"
        return ["post-punk"]

    monkeypatch.setattr(listenbrainz, "artist_genres", fake_mb_genres)
    await coro

    assert stored(db, "32")["source"] == "musicbrainz"
    assert stored(db, "32")["genres"] == {
        "leaves": ["Post-Punk"],
        "umbrellas": ["Rock & Alternative"],
    }


async def test_both_sources_empty_is_cached_and_retried_later(db, monkeypatch, scheduled):
    fake, calls = deezer_fake(
        {"/artist/33/albums": catalog.CatalogError("deezer down")},
        {},
    )
    monkeypatch.setattr(catalog, "deezer", fake)

    first = await genres.artist_genres(db, "33", "Band Empty")
    assert first == {"leaves": [], "umbrellas": []}
    assert stored(db, "33")["source"] == "pending"
    assert len(scheduled) == 1

    coro = scheduled.pop()

    async def fake_mb_empty(db_path, name):
        return []

    monkeypatch.setattr(listenbrainz, "artist_genres", fake_mb_empty)
    await coro
    assert stored(db, "33")["source"] == "none"

    second = await genres.artist_genres(db, "33", "Band Empty")
    assert second == {"leaves": [], "umbrellas": []}
    assert len(calls) == 1, "пустой ответ закэширован, повторно не спрашиваем"
    assert scheduled == []

    with connect(db) as conn:
        conn.execute(
            "UPDATE artist_genres SET fetched_at = datetime('now', '-2 days') "
            "WHERE artist_id = '33'"
        )
    await genres.artist_genres(db, "33", "Band Empty")
    assert len(calls) == 2, "через сутки пустой ответ можно спросить снова"


async def test_unknown_name_without_tags_stores_definitive_empty(db, monkeypatch, scheduled):
    fake, _ = deezer_fake(
        {"/artist/35/albums": {"data": []}},
        {},
    )
    monkeypatch.setattr(catalog, "deezer", fake)

    result = await genres.artist_genres(db, "35", "")

    assert result == {"leaves": [], "umbrellas": []}
    assert stored(db, "35")["source"] == "none"
    assert scheduled == [], "без имени MusicBrainz не спросить"


async def test_musicbrainz_genres_helper_caches_and_does_not_cache_failures(db, monkeypatch):
    state = {
        "genres": {"genres": [{"name": "phonk", "count": 2}]},
        "flaky": None,
    }
    seen: list[str] = []

    async def handler(url, params):
        seen.append(url)
        if url.endswith("/artist"):
            query = str(params.get("query") or "")
            mbid = "mbid-3" if "Flaky" in query else "mbid-2"
            name = "Band Flaky" if mbid == "mbid-3" else "Band MB2"
            return {"artists": [{"id": mbid, "name": name, "score": 100}]}
        if "/mbid-3" in url:
            return state["flaky"]
        return state["genres"]

    monkeypatch.setattr(listenbrainz, "_get_json", handler)

    assert await listenbrainz.artist_genres(db, "Band MB2") == ["phonk"]
    assert await listenbrainz.artist_genres(db, "Band MB2") == ["phonk"]
    assert len(seen) == 2, "поиск MBID + один запрос жанров, дальше из кэша"

    assert await listenbrainz.artist_genres(db, "Band Flaky") is None
    state["flaky"] = {"genres": [{"name": "house", "count": 1}]}
    assert await listenbrainz.artist_genres(db, "Band Flaky") == ["house"]
    assert listenbrainz.cached_artist_genres(db, "Band Flaky") == ["house"]
