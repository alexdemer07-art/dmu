"""Фоновое обогащение треков: очередь, TTL, backoff, уступка клику и цикл."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import catalog, charts, enrich, genres, home, listenbrainz, track_genres, youtube_meta
from app.config import Settings
from app.db import connect, init_db
from app.main import create_app

pytestmark = pytest.mark.anyio


@pytest.fixture()
def db(tmp_path) -> Path:
    path = tmp_path / "dmu.db"
    init_db(path)
    with connect(path) as conn:
        conn.execute("INSERT INTO users(id, username) VALUES('u1', 'user1')")
    return path


def seed_track(
    db: Path,
    track_id: str = "tr_1",
    *,
    title: str = "Song",
    artist: str = "Artist",
    album_id: str | None = "al_1",
    liked: bool = False,
) -> None:
    with connect(db) as conn:
        conn.execute("INSERT OR IGNORE INTO artists(id, name) VALUES('ar_1', ?)", (artist,))
        if album_id:
            conn.execute(
                "INSERT OR IGNORE INTO albums(id, artist_id, name) VALUES(?, 'ar_1', 'Album')",
                (album_id,),
            )
        conn.execute(
            "INSERT OR IGNORE INTO tracks(id, artist_id, album_id, title, duration) "
            "VALUES(?, 'ar_1', ?, ?, 200)",
            (track_id, album_id, title),
        )
        if liked:
            conn.execute(
                "INSERT OR IGNORE INTO likes(user_id, track_id) VALUES('u1', ?)",
                (track_id,),
            )


def fake_deezer(calls: list[str], *, genres_list: list[str] | None = None):
    async def deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        calls.append(path)
        if path.startswith("/album/"):
            return {"genres": {"data": [{"name": name} for name in (genres_list or [])]}}
        raise catalog.CatalogError(f"unexpected {path}")

    return deezer


def fake_meta(meta: dict | None):
    calls: list[tuple] = []

    def fetch(artist, title, duration=None, **kwargs):
        calls.append((artist, title, duration))
        return meta

    return fetch, calls


async def test_enqueue_accepts_cards_and_queue_precedes_liked(db, monkeypatch):
    seed_track(db, "tr_1", title="Liked One", liked=True)
    assert enrich.enqueue_tracks(
        db,
        [{"id": "5", "title": "Song 5", "artist": "Artist 5", "duration": 200}],
        priority=5,
    ) == 1
    assert enrich.next_target(db)["track_id"] == "tr_5"
    assert enrich.next_target(db)["from_queue"] is True

    monkeypatch.setattr(
        youtube_meta,
        "fetch_meta",
        lambda artist, title, duration=None, **kwargs: {
            "id": "vid5",
            "title": "Song 5",
            "tags": ["phonk"],
        },
    )
    result = await enrich.enrich_one(db)
    assert result is not None
    assert result["track_id"] == "tr_5"
    assert result["state"] == "done"
    assert result["fetched"] == ["youtube"]
    assert enrich.next_target(db)["track_id"] == "tr_1"


async def test_enrich_one_fetches_deezer_album_and_youtube_and_persists(db, monkeypatch):
    seed_track(db, "tr_1", liked=True)
    calls: list[str] = []
    meta_calls: list[tuple] = []

    async def deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        calls.append(path)
        return {"genres": {"data": [{"name": "Electronic"}]}}

    monkeypatch.setattr(catalog, "deezer", deezer)
    seen = []

    def fetch(artist, title, duration=None, **kwargs):
        seen.append((artist, title, duration))
        return {"id": "vid1", "title": "Song", "tags": ["phonk"], "uploader": "Artist"}

    monkeypatch.setattr(youtube_meta, "fetch_meta", fetch)

    result = await enrich.enrich_one(db)
    assert result == {
        "track_id": "tr_1",
        "state": "done",
        "fetched": ["deezer", "youtube"],
        "errors": [],
    }
    assert calls == ["/album/1"]
    assert seen == [("Artist", "Song", 200)]

    with connect(db) as conn:
        rows = conn.execute(
            "SELECT provider FROM track_sources WHERE track_id = 'tr_1' ORDER BY provider"
        ).fetchall()
    assert [row["provider"] for row in rows] == ["deezer", "youtube"]
    genres_result = track_genres.genres_for_track(db, "tr_1")
    assert genres_result["leaves"] == ["Phonk"]
    assert genres_result["umbrellas"] == ["Electronic", "Hip-Hop & R&B"]
    assert genres_result["primary_umbrella"] == "Electronic"
    assert genres_result["sources"] == ["deezer", "youtube"]
    assert enrich.next_target(db) is None


async def test_positive_and_empty_ttls(db, monkeypatch):
    seed_track(db, "tr_1", album_id=None, liked=True)
    meta_calls = []
    state = {"meta": {"status": "no_match"}}

    def fetch(artist, title, duration=None, **kwargs):
        meta_calls.append((artist, title))
        return state["meta"]

    monkeypatch.setattr(youtube_meta, "fetch_meta", fetch)

    first = await enrich.enrich_one(db)
    assert first["state"] == "done"
    assert len(meta_calls) == 1
    # Пустой ответ YouTube живёт 7 дней: сразу повторно трек не берём.
    assert enrich.next_target(db) is None

    with connect(db) as conn:
        conn.execute(
            "UPDATE track_sources SET fetched_at = datetime('now', '-8 days') "
            "WHERE track_id = 'tr_1' AND provider = 'youtube'"
        )
    assert enrich.next_target(db)["track_id"] == "tr_1"

    state["meta"] = {"id": "vid1", "title": "Song", "tags": ["phonk"]}
    second = await enrich.enrich_one(db)
    assert second["state"] == "done"
    assert len(meta_calls) == 2
    assert track_genres.genres_for_track(db, "tr_1")["leaves"] == ["Phonk"]
    # Положительный ответ YouTube живёт 30 дней.
    assert enrich.next_target(db) is None
    with connect(db) as conn:
        conn.execute(
            "UPDATE track_sources SET fetched_at = datetime('now', '-31 days') "
            "WHERE track_id = 'tr_1' AND provider = 'youtube'"
        )
    assert enrich.next_target(db)["track_id"] == "tr_1"


async def test_error_keeps_queue_increments_attempts_and_saves_last_error(db, monkeypatch):
    seed_track(db, "tr_1", album_id=None, liked=False)
    enrich.enqueue_tracks(db, ["tr_1"], priority=10)
    calls = {"n": 0}

    def fetch(artist, title, duration=None, **kwargs):
        calls["n"] += 1
        return None

    monkeypatch.setattr(youtube_meta, "fetch_meta", fetch)
    result = await enrich.enrich_one(db)
    assert result["state"] == "error"
    assert result["errors"] == ["youtube"]
    with connect(db) as conn:
        row = conn.execute(
            "SELECT attempts, last_error FROM track_enrich_queue WHERE track_id = 'tr_1'"
        ).fetchone()
    assert (row["attempts"], row["last_error"]) == (1, "youtube")
    assert enrich.next_target(db)["track_id"] == "tr_1"

    monkeypatch.setattr(
        youtube_meta,
        "fetch_meta",
        lambda artist, title, duration=None, **kwargs: {
            "id": "vid1",
            "title": "Song",
            "tags": ["phonk"],
        },
    )
    second = await enrich.enrich_one(db)
    assert second["state"] == "done"
    with connect(db) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM track_enrich_queue WHERE track_id = 'tr_1'"
        ).fetchone()[0] == 0


def test_enqueue_validates_cards_and_prunes_old_queue(db):
    assert enrich.enqueue_tracks(db, ["", None, {}, {"id": ""}]) == 0
    enrich.enqueue_tracks(db, ["tr_old", "tr_fresh"])
    with connect(db) as conn:
        conn.execute(
            "UPDATE track_enrich_queue SET created_at = datetime('now', '-8 days') "
            "WHERE track_id = 'tr_old'"
        )
    assert enrich.prune_queue(db) == 1
    with connect(db) as conn:
        remaining = [
            row["track_id"]
            for row in conn.execute("SELECT track_id FROM track_enrich_queue").fetchall()
        ]
    assert remaining == ["tr_fresh"]


async def test_loop_yields_to_user_search_and_cancels(db, monkeypatch):
    waits: list[float] = []
    resolving_calls = {"n": 0}

    async def fake_wait(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) >= 3:
            raise asyncio.CancelledError

    def is_resolving() -> bool:
        resolving_calls["n"] += 1
        return resolving_calls["n"] == 1

    monkeypatch.setattr(enrich, "_wait", fake_wait)
    monkeypatch.setattr(enrich.sources, "is_resolving", is_resolving)
    calls: list[str] = []

    async def fake_one(db_path, *, skip=frozenset()):
        calls.append("one")
        return {"track_id": "tr_1", "state": "done", "fetched": ["youtube"], "errors": []}

    monkeypatch.setattr(enrich, "enrich_one", fake_one)
    with pytest.raises(asyncio.CancelledError):
        await enrich.enrich_loop(db, first_delay=0, interval=1, idle=2)
    assert calls == ["one"]
    assert waits == [0.0, 1.0, 1.0]


async def test_loop_backs_off_failed_target_and_passes_skip(db, monkeypatch):
    waits: list[float] = []
    seen_skips: list[frozenset] = []
    results = [
        {"track_id": "tr_1", "state": "error", "fetched": [], "errors": ["youtube"]},
        None,
    ]

    async def fake_wait(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) >= 3:
            raise asyncio.CancelledError

    async def fake_one(db_path, *, skip=frozenset()):
        seen_skips.append(frozenset(skip))
        return results.pop(0)

    monkeypatch.setattr(enrich, "_wait", fake_wait)
    monkeypatch.setattr(enrich.sources, "is_resolving", lambda: False)
    monkeypatch.setattr(enrich, "enrich_one", fake_one)
    with pytest.raises(asyncio.CancelledError):
        await enrich.enrich_loop(db, first_delay=0, interval=1, idle=2, backoff=600)
    assert seen_skips[0] == frozenset()
    assert "tr_1" in seen_skips[1]
    assert waits == [0.0, 1.0, 2.0]


async def test_loop_grows_backoff_for_target_that_keeps_failing(db, monkeypatch):
    """Вчерашний баг: 10-минутные ретраи одних и тех же битых целей навсегда
    занимали голову очереди и молотили yt-dlp каждые 20 секунд. Повторные
    ошибки одной цели должны увеличивать паузу, а не крутиться по кругу."""
    clock = {"now": 0.0}
    attempt_times: list[float] = []

    def fake_monotonic() -> float:
        return clock["now"]

    async def fake_wait(seconds: float) -> None:
        clock["now"] += float(seconds) + 1.0
        if len(attempt_times) >= 3:
            raise asyncio.CancelledError

    async def fake_one(db_path, *, skip=frozenset()):
        if "tr_bad" not in skip:
            attempt_times.append(clock["now"])
            return {"track_id": "tr_bad", "state": "error", "fetched": [], "errors": ["youtube"]}
        return {"track_id": "tr_other", "state": "done", "fetched": ["youtube"], "errors": []}

    monkeypatch.setattr(enrich.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(enrich, "_wait", fake_wait)
    monkeypatch.setattr(enrich.sources, "is_resolving", lambda: False)
    monkeypatch.setattr(enrich, "enrich_one", fake_one)
    with pytest.raises(asyncio.CancelledError):
        await enrich.enrich_loop(db, first_delay=0, interval=0, idle=0, backoff=10)
    assert len(attempt_times) == 3
    assert attempt_times[1] - attempt_times[0] >= 10
    assert attempt_times[2] - attempt_times[1] >= 20


async def test_lifespan_starts_enrich_loop_and_not_tags_loop(tmp_path, secret_key, monkeypatch):
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    started: list[str] = []

    async def fake_loop(*args, **kwargs):
        started.append(kwargs.get("name", ""))
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise

    async def enrich_loop(*args, **kwargs):
        started.append("enrich")

    monkeypatch.setattr(enrich, "enrich_loop", enrich_loop)
    monkeypatch.setattr(charts, "charts_loop", lambda *a, **k: fake_loop(name="charts"))
    monkeypatch.setattr(genres, "liked_genres_loop", lambda *a, **k: fake_loop(name="genres"))
    monkeypatch.setattr(home, "liked_albums_loop", lambda *a, **k: fake_loop(name="albums"))
    monkeypatch.setattr(listenbrainz, "tags_loop", lambda *a, **k: fake_loop(name="tags"))
    with TestClient(create_app(settings)):
        pass
    assert "enrich" in started
    assert "tags" not in started
