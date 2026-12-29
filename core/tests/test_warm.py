"""Прогрев волны: ссылки первых треков ищутся, пока человек выбирает.

Прогрев — фон: ответ на `/api/warm` уходит сразу, а поиск идёт в отдельном
потоке. Сеть в тестах подменяется, поэтому здесь проверяются порядок, лимит и
уступчивость настоящему запросу. Живой замер повтора — `scripts/smoke_sources.py`.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import sources
from app.config import Settings
from app.db import connect, init_db
from app.main import create_app
from app.routes import player
from app.tracks import TrackCard

USER = "tester"
PASSWORD = "secret"


@pytest.fixture()
def settings(tmp_path, secret_key) -> Settings:
    path = tmp_path / "dmu.db"
    # Схема нужна и без TestClient: `warm_tracks` пишет карточку в каталог.
    init_db(path)
    return Settings(
        db_path=path,
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )


@pytest.fixture()
def client(settings) -> TestClient:
    return TestClient(create_app(settings))


def auth() -> dict:
    return {"u": USER, "p": PASSWORD, "v": "1.15.0", "c": "test", "f": "json"}


def card(index: int) -> dict:
    return {
        "id": str(1000 + index),
        "title": f"Трек {index}",
        "artist": "Сплин",
        "album": "Гранатовый альбом",
        "duration": 205,
        "source": "deezer",
    }


def stream(track_id: str) -> sources.Stream:
    return sources.Stream(
        track_id=track_id,
        provider=sources.PROVIDER_HITMO,
        url="https://ru.hitmoz.org/get/music/2025/x.mp3",
        mime="audio/mpeg",
    )


# --- маршрут: очередь прогрева ---------------------------------------------


def test_warm_endpoint_queues_only_the_first_tracks(client, monkeypatch):
    seen: list = []
    monkeypatch.setattr(
        player,
        "warm_tracks",
        lambda _settings, cards: (seen.extend(cards), 0)[1],
    )

    body = client.post(
        "/api/warm",
        params=auth(),
        json={"tracks": [card(index) for index in range(player.WARM_LIMIT + 2)]},
    ).json()

    assert body["queued"] == player.WARM_LIMIT
    assert [item.id for item in seen] == [str(1000 + index) for index in range(player.WARM_LIMIT)]


def test_warm_endpoint_requires_auth(client):
    body = client.post("/api/warm", json={"tracks": [card(1)]}).json()
    assert body["subsonic-response"]["error"]["code"] == 10


def test_warm_endpoint_without_tracks_does_nothing(client, monkeypatch):
    called: list[bool] = []
    monkeypatch.setattr(player, "warm_tracks", lambda _settings, _cards: called.append(True))

    body = client.post("/api/warm", params=auth(), json={"tracks": []}).json()

    assert body["queued"] == 0
    assert called == [], "пустой список не должен запускать фоновую работу"


def test_warm_endpoint_reaches_the_real_warmup(client, monkeypatch):
    """Фоновая задача получает настройки и карточки: проверяем сквозную проводку."""
    calls: list[str] = []
    monkeypatch.setattr(
        sources,
        "resolve",
        lambda db_path, track_id, *a, **k: (calls.append(track_id), stream(track_id))[1],
    )

    body = client.post("/api/warm", params=auth(), json={"tracks": [card(0)]}).json()

    assert body["queued"] == 1
    assert calls == ["tr_1000"], "карточка должна дойти до поиска под нашим id"


# --- сам прогрев -----------------------------------------------------------


def test_warm_tracks_resolves_in_wave_order(settings, monkeypatch):
    calls: list[tuple] = []

    bg_flags: list[bool] = []

    def fake_resolve(db_path, track_id, artist, title, duration=None, **kwargs):
        calls.append((track_id, artist, title))
        bg_flags.append(kwargs.get("background") is True)
        return stream(track_id)

    monkeypatch.setattr(sources, "resolve", fake_resolve)

    ready = player.warm_tracks(settings, [TrackCard(**card(index)) for index in range(3)])

    assert ready == 3
    assert [track for track, _, _ in calls] == ["tr_1000", "tr_1001", "tr_1002"]
    assert calls[0][1:] == ("Сплин", "Трек 0")
    assert bg_flags == [True, True, True], "прогрев идёт фоновой веткой и не держит клик"


def test_warm_tracks_yields_to_a_real_search(settings, monkeypatch):
    """Пользователь уже ищет трек — прогрев не отнимает у него единственное ядро."""
    calls: list[str] = []
    monkeypatch.setattr(
        sources,
        "resolve",
        lambda db_path, track_id, *a, **k: calls.append(track_id) or stream(track_id),
    )

    with sources._admission(False, False, None):
        ready = player.warm_tracks(settings, [TrackCard(**card(1))])

    assert ready == 0
    assert calls == []


def test_warm_tracks_survives_a_missing_source(settings, monkeypatch):
    """Один трек не нашёлся — остальные всё равно прогреваются."""
    calls: list[str] = []

    def fake_resolve(db_path, track_id, *args, **kwargs):
        calls.append(track_id)
        if track_id == "tr_1000":
            raise sources.SourceError("не нашлось")
        return stream(track_id)

    monkeypatch.setattr(sources, "resolve", fake_resolve)

    ready = player.warm_tracks(settings, [TrackCard(**card(index)) for index in range(2)])

    assert ready == 1
    assert calls == ["tr_1000", "tr_1001"]


def test_warm_tracks_stops_at_the_limit(settings, monkeypatch):
    """Лимит — часть контракта: прогрев не должен превращаться в поиск всей волны."""
    calls: list[str] = []
    monkeypatch.setattr(
        sources,
        "resolve",
        lambda db_path, track_id, *a, **k: calls.append(track_id) or stream(track_id),
    )

    cards = [TrackCard(**card(index)) for index in range(player.WARM_LIMIT + 2)]
    ready = player.warm_tracks(settings, cards)

    assert ready == player.WARM_LIMIT
    assert len(calls) == player.WARM_LIMIT


def test_warm_tracks_puts_cards_into_the_catalog(settings, monkeypatch):
    """Без строки в `tracks` ссылку некуда положить: `source_streams` ссылается на неё."""
    monkeypatch.setattr(sources, "resolve", lambda db_path, track_id, *a, **k: stream(track_id))

    player.warm_tracks(settings, [TrackCard(**card(7))])

    with connect(settings.db_path) as conn:
        row = conn.execute("SELECT title FROM tracks WHERE id = 'tr_1007'").fetchone()
    assert row["title"] == "Трек 7"
