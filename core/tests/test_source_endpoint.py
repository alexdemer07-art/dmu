"""`/api/source`: прямая ссылка клиенту без транзита байтов через сервер.

HitMo резолвит сервер и отдаёт адрес (mp3 не привязан к IP), поэтому клиент
качает напрямую с CDN. YouTube так нельзя — ссылка привязана к IP сервера,
поэтому сервер отвечает маркером `resolve: client`, а устройство резолвит само.

Сеть не трогается: `sources.resolve` подменяется, `_resolve_hitmo` /
`_resolve_youtube` — тоже.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import sources
from app.config import Settings
from app.db import connect, init_db
from app.main import create_app

USER = "tester"
PASSWORD = "secret-pass"

SOURCE_URL = "https://ru.hitmoz.org/get/music/20250812/splin_-_romans.mp3"
YOUTUBE_URL = "https://rr4---sn-abc.googlevideo.com/videoplayback?expire=4102444800&itag=140"


@pytest.fixture()
def settings(tmp_path, secret_key) -> Settings:
    return Settings(
        db_path=tmp_path / "data" / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )


@pytest.fixture()
def client(settings) -> TestClient:
    app = create_app(settings)
    seed_track(settings.db_path)
    return TestClient(app, base_url="https://testserver")


def seed_track(db_path: Path) -> None:
    with connect(db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_1', 'ar_1', 'Романс', 205)"
        )


def auth() -> dict:
    return {"u": USER, "p": PASSWORD, "v": "1.15.0", "c": "test", "f": "json"}


# --- роут --------------------------------------------------------------------


def test_source_returns_hitmo_direct_url(client, monkeypatch):
    """HitMo — сервер резолвит и отдаёт прямую ссылку, только его и спрашивает."""
    seen: dict = {}

    def fake_resolve(*args, **kwargs):
        seen["kwargs"] = kwargs
        return sources.Stream(
            track_id="tr_1",
            provider=sources.PROVIDER_HITMO,
            url=SOURCE_URL,
            mime="audio/mpeg",
            expires_at="2026-12-01 18:00:00",
        )

    monkeypatch.setattr(sources, "resolve", fake_resolve)

    body = client.get("/api/source/tr_1", params=auth()).json()

    assert body["status"] == "ok"
    assert body["provider"] == "hitmo"
    assert body["url"] == SOURCE_URL
    assert body["mime"] == "audio/mpeg"
    assert body["expires_at"] == "2026-12-01 18:00:00"
    assert seen["kwargs"]["providers"] == (sources.PROVIDER_HITMO,), "сервер спрашивает только HitMo"


def test_source_youtube_is_resolved_by_client(client, monkeypatch):
    """HitMo не нашёл — не ошибка: клиент достаёт YouTube-ссылку сам."""

    def miss(*args, **kwargs):
        raise sources.SourceError("hitmo не нашёл")

    monkeypatch.setattr(sources, "resolve", miss)

    body = client.get("/api/source/tr_1", params=auth()).json()

    assert body == {"status": "ok", "provider": "youtube", "resolve": "client"}


def test_source_unknown_track_is_70(client, monkeypatch):
    """Трек не заведён карточкой — честный код 70, а не поиск и не 500."""
    monkeypatch.setattr(sources, "resolve", lambda *a, **k: pytest.fail("нечего искать"))

    body = client.get("/api/source/tr_nope", params=auth()).json()
    assert body["subsonic-response"]["error"]["code"] == 70


def test_source_requires_auth(client):
    """Ссылка на звук не анонимна: без `u`/`p` — код 10."""
    body = client.get("/api/source/tr_1").json()
    assert body["subsonic-response"]["error"]["code"] == 10


# --- фильтр провайдера в резолвере -------------------------------------------


def _db_with_track(tmp_path: Path) -> Path:
    path = tmp_path / "dmu.db"
    init_db(path)
    with connect(path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Rammstein')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_1', 'ar_1', 'Sonne', 200)"
        )
    return path


def test_providers_filter_skips_other_sources(tmp_path, monkeypatch):
    """Узкий поиск трогает только запрошенный источник и не помнит промах."""
    path = _db_with_track(tmp_path)
    monkeypatch.setattr(sources, "_FAILURES", {}, raising=False)
    calls: list[str] = []

    def hitmo_miss(*args, **kwargs):
        calls.append("hitmo")
        return None

    def youtube_hit(*args, **kwargs):
        calls.append("youtube")
        return sources.Candidate(
            provider=sources.PROVIDER_YOUTUBE, url=YOUTUBE_URL, mime="audio/mp4"
        )

    monkeypatch.setattr(sources, "_resolve_hitmo", hitmo_miss)
    monkeypatch.setattr(sources, "_resolve_youtube", youtube_hit)

    with pytest.raises(sources.SourceError):
        sources.resolve(
            path, "tr_1", "Rammstein", "Sonne", 200,
            providers=(sources.PROVIDER_HITMO,),
        )

    assert calls == ["hitmo"], "YouTube не должен пробоваться при узком поиске"
    assert sources._FAILURES == {}, "промах узкого поиска не должен закрывать полный"

    # Полный `/api/stream` после него всё ещё может взять YouTube.
    stream = sources.resolve(path, "tr_1", "Rammstein", "Sonne", 200)
    assert stream.provider == sources.PROVIDER_YOUTUBE


def test_providers_filter_returns_cached_hitmo(tmp_path, monkeypatch):
    """Живая HitMo-ссылка из кэша отдаётся без поиска даже при узком фильтре."""
    path = _db_with_track(tmp_path)
    monkeypatch.setattr(sources, "_FAILURES", {}, raising=False)
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO source_streams(track_id, provider, url, mime, expires_at, last_ok_at) "
            "VALUES('tr_1', 'hitmo', ?, 'audio/mpeg', '2999-01-01 00:00:00', '2026-12-01 12:00:00')",
            (SOURCE_URL,),
        )

    monkeypatch.setattr(sources, "_resolve_hitmo", lambda *a, **k: pytest.fail("кэш уже есть"))

    stream = sources.resolve(
        path, "tr_1", "Rammstein", "Sonne", 200,
        providers=(sources.PROVIDER_HITMO,),
    )
    assert stream.url == SOURCE_URL
