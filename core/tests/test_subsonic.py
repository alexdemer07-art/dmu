"""Проверка контракта Subsonic: логин, оболочка ответов, заглушки."""

from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.main import create_app

USER = "tester"
PASSWORD = "secret"


@pytest.fixture()
def client(tmp_path, secret_key):
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    return TestClient(create_app(settings))


def params(**extra) -> dict:
    base = {"u": USER, "p": PASSWORD, "v": "1.15.0", "c": "test", "f": "json"}
    base.update(extra)
    return base


def test_ping_with_password(client):
    response = client.get("/rest/ping.view", params=params())
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["version"] == "1.15.0"
    assert body["type"] == "dmu"


def test_ping_with_token_and_salt(client):
    salt = "abc123"
    token = hashlib.md5((PASSWORD + salt).encode()).hexdigest()
    response = client.get("/rest/ping.view", params=params(p=None, t=token, s=salt))
    assert response.json()["subsonic-response"]["status"] == "ok"


def test_wrong_password_returns_subsonic_error(client):
    response = client.get("/rest/ping.view", params=params(p="nope"))
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 40


def test_cyrillic_password_does_not_crash(client):
    # Регресс: hmac.compare_digest падал на не-ASCII строках и отдавал голый 500.
    response = client.get("/rest/ping.view", params=params(p="ПАРОЛЬ"))
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 40


def test_cyrillic_username_does_not_crash(client):
    response = client.get("/rest/ping.view", params=params(u="Демер"))
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 40


def test_missing_auth_params(client):
    response = client.get("/rest/ping.view", params={"u": USER})
    assert response.json()["subsonic-response"]["error"]["code"] == 10


def test_music_folders(client):
    body = client.get("/rest/getMusicFolders.view", params=params()).json()
    folders = body["subsonic-response"]["musicFolders"]["musicFolder"]
    assert folders == [{"id": "1", "name": "Music"}]


def test_artists_empty_but_valid(client):
    body = client.get("/rest/getArtists.view", params=params()).json()
    artists = body["subsonic-response"]["artists"]
    assert "ignoredArticles" in artists
    assert artists["index"] == []


def test_unknown_method_is_reported_not_crashing(client):
    response = client.get("/rest/whatever.view", params=params())
    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert "Unsupported method" in body["error"]["message"]


def test_stub_method_returns_empty_payload(client):
    body = client.get("/rest/getPlaylists.view", params=params()).json()
    assert body["subsonic-response"]["status"] == "ok"
    assert body["subsonic-response"]["playlists"] == {}


def test_stream_reports_unknown_track(client):
    body = client.get("/rest/stream.view", params=params(id="tr_does_not_exist")).json()
    error = body["subsonic-response"]["error"]
    assert error["code"] == 70
    assert "not found" in error["message"].lower()


def test_healthz(client):
    assert client.get("/healthz").json()["status"] == "ok"


def test_web_ui_is_served(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "DMU" in response.text
    assert "/rest/ping.view" not in response.text  # это уже страница, а не JSON-визитка


def test_import_creates_like_for_library(client):
    payload = {
        "id": "3135556",
        "title": "Harder, Better, Faster, Stronger",
        "artist": "Daft Punk",
        "artist_id": "27",
        "album": "Discovery",
        "album_id": "302127",
        "duration": 224,
        "cover": "https://x/cover.jpg",
        "preview": "https://x/preview.mp3",
    }
    created = client.post("/api/import/commit", params=params(), json={"tracks": [payload]}).json()
    assert created["status"] == "ok"
    assert created["added"] == 1
    assert created["queued"] == 0

    likes = client.get("/api/likes", params=params()).json()["tracks"]
    assert len(likes) == 1
    assert likes[0]["artist"] == "Daft Punk"
    assert likes[0]["state"] == "queued"
    assert likes[0]["preview"] == "https://x/preview.mp3"

    # Повторный импорт не должен плодить дубли лайков.
    client.post("/api/import/commit", params=params(), json={"tracks": [payload]})
    with connect(client.app.state.settings.db_path) as conn:
        likes_count = conn.execute("SELECT COUNT(*) AS n FROM likes").fetchone()["n"]
    assert likes_count == 1

    removed = client.get("/rest/unstar.view", params={**params(), "id": "tr_3135556"})
    assert removed.json()["subsonic-response"]["status"] == "ok"
    assert client.get("/api/likes", params=params()).json()["tracks"] == []
