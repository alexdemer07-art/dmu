"""Дневные снимки чартов: время МСК, резолв Яндекса, устойчивость к ошибкам."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app import catalog, charts, yandex
from app.config import Settings
from app.db import connect
from app.main import create_app

UTC = timezone.utc


def _prepare(tmp_path, secret_key) -> Settings:
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret-pass",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    create_app(settings)
    return settings


def raw_track(track_id: int, title: str, artist: str = "Artist") -> dict:
    return {
        "id": track_id,
        "title": title,
        "title_short": title,
        "duration": 200,
        "explicit_lyrics": False,
        "artist": {"id": track_id * 10, "name": artist},
        "album": {"id": track_id * 100, "title": f"Album {track_id}"},
    }


# --- время -----------------------------------------------------------------


def test_msk_time_helpers_handle_midnight_boundary():
    # 20:59:59 UTC = 23:59:59 МСК того же дня.
    before = datetime(2026, 12, 19, 20, 59, 59, tzinfo=UTC)
    assert charts.msk_date(before) == "2026-12-19"
    assert charts.next_midnight_msk(before) == datetime(
        2026, 12, 20, 0, 0, tzinfo=charts.MSK
    )
    # 21:00:00 UTC = 00:00:00 МСК уже следующих суток; "ближайшая" полночь — через сутки.
    at = datetime(2026, 12, 19, 21, 0, 0, tzinfo=UTC)
    assert charts.msk_date(at) == "2026-12-20"
    assert charts.next_midnight_msk(at) == datetime(
        2026, 12, 21, 0, 0, tzinfo=charts.MSK
    )


# --- хранение --------------------------------------------------------------


def test_read_chart_handles_missing_and_broken_snapshot(tmp_path, secret_key):
    settings = _prepare(tmp_path, secret_key)
    assert charts.read_chart(settings.db_path, "world") == []
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO meta(key, value) VALUES('chart_world', 'not json')")
    assert charts.read_chart(settings.db_path, "world") == []


# --- сборка ----------------------------------------------------------------


@pytest.mark.anyio
async def test_fetch_world_takes_deezer_chart_cards(tmp_path, secret_key, monkeypatch):
    settings = _prepare(tmp_path, secret_key)

    async def fake_deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        assert path == "/chart/0/tracks"
        return {"data": [raw_track(1, "One"), raw_track(2, "Two"), raw_track(3, "Three")]}

    monkeypatch.setattr(catalog, "deezer", fake_deezer)
    cards = await charts.fetch_world(settings.db_path, limit=2)
    assert [c["id"] for c in cards] == ["1", "2"]
    assert cards[0]["title"] == "One"


@pytest.mark.anyio
async def test_fetch_russia_resolves_only_confident_matches_in_order(
    tmp_path, secret_key, monkeypatch
):
    settings = _prepare(tmp_path, secret_key)

    async def fake_chart(limit=100):
        return ["MACAN - Без названия 2", "Кто-то - Не найден", "Сплин - Романс"]

    async def fake_search(db_path, query, limit=25):
        if "MACAN" in query:
            return {"tracks": [{"id": "10", "title": "Без названия 2", "artist": "MACAN", "artist_id": "1", "album_id": "100"}]}
        if "Сплин" in query:
            return {"tracks": [{"id": "20", "title": "Романс", "artist": "Сплин", "artist_id": "2", "album_id": "200"}]}
        return {"tracks": [{"id": "99", "title": "Совсем другое", "artist": "Другой", "artist_id": "3", "album_id": "300"}]}

    monkeypatch.setattr(yandex, "chart_tracks", fake_chart)
    monkeypatch.setattr(catalog, "search", fake_search)

    cards = await charts.fetch_russia(settings.db_path, limit=30)
    assert [c["id"] for c in cards] == ["10", "20"]
    assert [c["title"] for c in cards] == ["Без названия 2", "Романс"]


@pytest.mark.anyio
async def test_refresh_writes_snapshot_and_failure_keeps_old(
    tmp_path, secret_key, monkeypatch
):
    settings = _prepare(tmp_path, secret_key)
    moment = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)

    calls = {"world": 0, "russia": 0}

    async def world(db_path):
        calls["world"] += 1
        return [{"id": "1", "title": "World"}]

    async def russia(db_path):
        calls["russia"] += 1
        return [{"id": "10", "title": "Russia"}]

    monkeypatch.setattr(charts, "fetch_world", world)
    monkeypatch.setattr(charts, "fetch_russia", russia)

    assert await charts.refresh_charts(settings.db_path, now=moment) == 2
    assert [c["id"] for c in charts.read_chart(settings.db_path, "world")] == ["1"]
    assert [c["id"] for c in charts.read_chart(settings.db_path, "russia")] == ["10"]
    assert charts.snapshot_date(settings.db_path, "world") == "2026-12-19"

    # На следующий день РФ падает: мир обновляется, старый снимок РФ остаётся.
    next_day = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)

    async def world_new(db_path):
        return [{"id": "2", "title": "World 2"}]

    async def russia_fail(db_path):
        raise RuntimeError("яндекс лёг")

    monkeypatch.setattr(charts, "fetch_world", world_new)
    monkeypatch.setattr(charts, "fetch_russia", russia_fail)
    assert await charts.refresh_charts(settings.db_path, now=next_day) == 1
    assert [c["id"] for c in charts.read_chart(settings.db_path, "world")] == ["2"]
    assert [c["id"] for c in charts.read_chart(settings.db_path, "russia")] == ["10"]
    assert charts.snapshot_date(settings.db_path, "russia") == "2026-12-19"


@pytest.mark.anyio
async def test_ensure_charts_fresh_only_fetches_for_todays_msk_date(
    tmp_path, secret_key, monkeypatch
):
    settings = _prepare(tmp_path, secret_key)
    moment = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    calls = {"world": 0, "russia": 0}

    async def world(db_path):
        calls["world"] += 1
        return [{"id": "1", "title": "World"}]

    async def russia(db_path):
        calls["russia"] += 1
        return [{"id": "10", "title": "Russia"}]

    monkeypatch.setattr(charts, "fetch_world", world)
    monkeypatch.setattr(charts, "fetch_russia", russia)

    assert await charts.ensure_charts_fresh(settings.db_path, now=moment) == 2
    assert calls == {"world": 1, "russia": 1}

    # Тот же день МСК — сеть не нужна.
    assert await charts.ensure_charts_fresh(settings.db_path, now=moment) == 0
    assert calls == {"world": 1, "russia": 1}

    # Утро следующего дня (22:00 UTC предыдущих суток ещё 01:00 МСК) — уже новый день.
    next_msk_day = datetime(2026, 12, 19, 22, 0, tzinfo=UTC)
    assert charts.msk_date(next_msk_day) == "2026-12-20"
    assert await charts.ensure_charts_fresh(settings.db_path, now=next_msk_day) == 2
    assert calls == {"world": 2, "russia": 2}
