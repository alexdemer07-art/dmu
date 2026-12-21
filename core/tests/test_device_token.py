"""Device-токен: вход нативного клиента без пароля в каждом запросе.

`POST /api/auth/token` выдаёт токен в JSON (это цель, а не утечка), клиент
носит его в `Authorization: Bearer`. Cookie-путь и сервисный `DMU_API_TOKEN`
продолжают работать как раньше.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app import sources
from app.config import Settings
from app.db import connect
from app.main import create_app

USER = "tester"
PASSWORD = "secret-pass"

SOURCE_URL = "https://ru.hitmoz.org/get/music/20250812/splin_-_romans.mp3"


def make_settings(tmp_path, secret_key) -> Settings:
    return Settings(
        db_path=tmp_path / "data" / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )


def seed_track(db_path: Path) -> None:
    with connect(db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_1', 'ar_1', 'Романс', 205)"
        )


def make_client(tmp_path, secret_key) -> tuple[TestClient, Settings]:
    settings = make_settings(tmp_path, secret_key)
    app = create_app(settings)
    seed_track(settings.db_path)
    return TestClient(app, base_url="https://testserver"), settings


def issue_token(client: TestClient) -> str:
    response = client.post(
        "/api/auth/token", json={"username": USER, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response.json()["subsonic-response"]["token"]


def test_token_endpoint_returns_device_token_without_cookie(tmp_path, secret_key):
    """Успех: токен в теле, cookie веб-сессии не ставится — это другой вход."""
    client, _ = make_client(tmp_path, secret_key)

    response = client.post(
        "/api/auth/token", json={"username": USER, "password": PASSWORD}
    )

    assert response.status_code == 200
    body = response.json()["subsonic-response"]
    assert body["status"] == "ok"
    assert body["user"]["username"] == USER
    assert isinstance(body["token"], str) and len(body["token"]) > 20
    assert "set-cookie" not in {key.lower() for key in response.headers}


def test_token_endpoint_rejects_wrong_password(tmp_path, secret_key):
    """Неверный пароль — код 40 и ни намёка на токен."""
    client, _ = make_client(tmp_path, secret_key)

    body = client.post(
        "/api/auth/token", json={"username": USER, "password": "nope"}
    ).json()["subsonic-response"]

    assert body["error"]["code"] == 40
    assert "token" not in body


def test_device_token_works_as_bearer(tmp_path, secret_key, monkeypatch):
    """Device-токен проходит ту же защиту, что cookie, и не требует CSRF."""
    client, settings = make_client(tmp_path, secret_key)
    token = issue_token(client)

    def fake_resolve(*args, **kwargs):
        return sources.Stream(
            track_id="tr_1",
            provider=sources.PROVIDER_HITMO,
            url=SOURCE_URL,
            mime="audio/mpeg",
        )

    monkeypatch.setattr(sources, "resolve", fake_resolve)

    response = client.get(
        "/api/source/tr_1", headers={"authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200
    assert response.json()["provider"] == "hitmo"

    # Без токена тот же путь закрыт.
    anonymous = client.get("/api/source/tr_1").json()["subsonic-response"]
    assert anonymous["error"]["code"] == 10


def test_device_token_works_on_rest_ping(tmp_path, secret_key):
    """`/rest/*` тоже принимает Bearer device-токен — как в бою, без cookie."""
    client, _ = make_client(tmp_path, secret_key)
    token = issue_token(client)

    body = client.get(
        "/rest/ping.view", headers={"authorization": f"Bearer {token}"}
    ).json()["subsonic-response"]

    assert body["status"] == "ok"
    assert body["version"] == "1.15.0"


def test_revoked_device_token_is_rejected(tmp_path, secret_key, monkeypatch):
    """Отзыв = удаление строки сессии: токен сразу бесполезен."""
    client, settings = make_client(tmp_path, secret_key)
    token = issue_token(client)
    # Если авторизация ошибочно пропустит — не пойдём в сеть.
    monkeypatch.setattr(
        sources, "resolve", lambda *a, **k: (_ for _ in ()).throw(sources.SourceError("x"))
    )

    with connect(settings.db_path) as conn:
        conn.execute("DELETE FROM sessions WHERE kind = 'device'")

    body = client.get(
        "/api/source/tr_1", headers={"authorization": f"Bearer {token}"}
    ).json()["subsonic-response"]
    assert body["error"]["code"] == 40


def test_disabled_user_loses_device_token(tmp_path, secret_key, monkeypatch):
    """Отключённый пользователь теряет и device-токен, как и cookie."""
    client, settings = make_client(tmp_path, secret_key)
    token = issue_token(client)
    monkeypatch.setattr(
        sources, "resolve", lambda *a, **k: (_ for _ in ()).throw(sources.SourceError("x"))
    )

    with connect(settings.db_path) as conn:
        conn.execute("UPDATE users SET disabled_at = datetime('now')")

    body = client.get(
        "/api/source/tr_1", headers={"authorization": f"Bearer {token}"}
    ).json()["subsonic-response"]
    assert body["error"]["code"] == 40
