"""Прокси превью: свежий токен, Range, allowlist и обязательный вход."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.routes import preview

FRESH = "https://cdnt-preview.dzcdn.net/api/1/1/x.mp3?hdnea=exp=1"


@pytest.fixture()
def client(tmp_path, secret_key):
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    return TestClient(create_app(settings))


def auth() -> dict:
    return {"u": "tester", "p": "secret", "v": "1.15.0", "c": "test", "f": "json"}


class FakeUpstream:
    status_code = 200
    headers = {
        "content-type": "audio/mpeg",
        "content-length": "8",
        "accept-ranges": "bytes",
    }

    async def aiter_raw(self):
        yield b"RIFF"
        yield b"data"

    async def aclose(self):
        pass


class FakeClient:
    async def aclose(self):
        pass


def test_preview_proxies_full_file_and_ignores_range(client, monkeypatch):
    seen = {}

    async def fake_preview(db_path, deezer_id, *, ttl=300):
        seen["id"] = deezer_id
        return FRESH

    async def fake_open(url, headers):
        seen["url"] = url
        seen["headers"] = headers
        return FakeClient(), FakeUpstream()

    monkeypatch.setattr(preview.catalog, "track_preview", fake_preview)
    monkeypatch.setattr(preview, "_open_preview", fake_open)

    response = client.get(
        "/api/preview",
        params={**auth(), "track_id": "3135553"},
        headers={"range": "bytes=0-7"},
    )

    assert response.status_code == 200
    assert response.content == b"RIFFdata"
    assert response.headers["content-type"] == "audio/mpeg"
    assert seen == {"id": "3135553", "url": FRESH, "headers": {}}


def test_preview_rejects_foreign_host(client, monkeypatch):
    async def fake_preview(db_path, deezer_id, *, ttl=300):
        return "https://evil.example/audio.mp3"

    monkeypatch.setattr(preview.catalog, "track_preview", fake_preview)

    body = client.get("/api/preview", params={**auth(), "track_id": "1"}).json()
    assert body["subsonic-response"]["error"]["code"] == 70


def test_preview_rejects_non_numeric_id(client):
    body = client.get("/api/preview", params={**auth(), "track_id": "abc"}).json()
    assert body["subsonic-response"]["error"]["code"] == 10


def test_preview_requires_auth(client):
    body = client.get("/api/preview", params={"track_id": "1"}).json()
    assert body["subsonic-response"]["error"]["code"] == 10
