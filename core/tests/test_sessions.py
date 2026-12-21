"""Веб-сессии: cookie вместо пароля в `localStorage` и CSRF на не-GET.

Проверяется то, что нельзя увидеть глазами в браузере: атрибуты cookie, хеш
токена в базе, поведение просроченной и отозванной сессии, и то, что запросы
Subsonic-клиентов (u/p, t+s, Bearer) не начали требовать CSRF-заголовок.

Тесты ходят на `https://testserver`: cookie помечена `Secure`, и по http клиент
её просто не отправит — ровно как настоящий браузер.
"""

from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.main import create_app
from app.sessions import SESSION_COOKIE

USER = "alice"
PASSWORD = "secret-pass"
API_TOKEN = "service-token"


def make_settings(tmp_path, secret_key, *, api_token=None) -> Settings:
    return Settings(
        db_path=tmp_path / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
        api_token=api_token,
    )


@pytest.fixture()
def settings(tmp_path, secret_key) -> Settings:
    return make_settings(tmp_path, secret_key)


@pytest.fixture()
def client(settings) -> TestClient:
    return TestClient(create_app(settings), base_url="https://testserver")


def params(**extra) -> dict:
    base = {"u": USER, "p": PASSWORD, "v": "1.15.0", "c": "test", "f": "json"}
    base.update(extra)
    return base


def code(response) -> int:
    return response.json()["subsonic-response"]["error"]["code"]


def login(client, username=USER, password=PASSWORD) -> object:
    return client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )


CSRF = {"X-DMU-CSRF": "1"}


def test_login_sets_httponly_cookie(client):
    response = login(client)
    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"

    raw = response.headers["set-cookie"]
    lowered = raw.lower()
    assert f"{SESSION_COOKIE}=" in lowered
    assert "httponly" in lowered
    assert "secure" in lowered
    assert "samesite=lax" in lowered
    # Токен живёт только в cookie: в теле ответа его быть не должно.
    assert response.text.count("subsonic-response") == 1
    assert "token" not in response.json()["subsonic-response"]


def test_token_is_stored_hashed(client, settings):
    login(client)
    token = client.cookies.get(SESSION_COOKIE)
    assert token

    with connect(settings.db_path) as conn:
        row = conn.execute("SELECT token_hash, kind FROM sessions").fetchone()

    assert row["kind"] == "web"
    assert row["token_hash"] != token
    assert row["token_hash"] == hashlib.sha256(token.encode()).hexdigest()


def test_cookie_grants_api_access(client):
    login(client)
    response = client.get("/api/likes")
    assert response.status_code == 200
    assert response.json()["tracks"] == []


def test_without_any_credentials_api_asks_for_login(client):
    """Ни cookie, ни `u`: ответ как у Subsonic — «нет параметра u».

    Веб считает поводом показать форму и код 10, и код 40: разницы для него нет.
    """
    assert code(client.get("/api/likes")) == 10


def test_bogus_cookie_is_40(client):
    """Cookie есть, но такой сессии нет: это «не вошёл», а не «забыл параметр»."""
    client.cookies.set(SESSION_COOKIE, "not-a-session")
    assert code(client.get("/api/likes")) == 40


def test_expired_session_is_rejected_and_removed(client, settings):
    login(client)
    with connect(settings.db_path) as conn:
        conn.execute("UPDATE sessions SET expires_at = datetime('now', '-1 minute')")

    assert code(client.get("/api/likes")) == 40

    with connect(settings.db_path) as conn:
        left = conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"]
    assert left == 0, "просроченную сессию убираем, а не храним вечно"


def test_disabled_user_loses_session(client, settings):
    login(client)
    with connect(settings.db_path) as conn:
        conn.execute("UPDATE users SET disabled_at = datetime('now')")

    assert code(client.get("/api/likes")) == 40


def test_logout_invalidates_session(client, settings):
    login(client)
    assert client.get("/api/likes").json()["tracks"] == []

    response = client.post("/api/auth/logout", headers=CSRF)
    assert response.json()["subsonic-response"]["logged_out"] is True

    with connect(settings.db_path) as conn:
        left = conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"]
    assert left == 0

    # Сервер погасил cookie в ответе, поэтому следующий запрос приходит без неё:
    # отсюда 10 («нет u»), а не 40. Важно, что доступа нет.
    assert code(client.get("/api/likes")) in (10, 40)


def test_non_get_with_cookie_requires_csrf(client):
    login(client)
    payload = {"id": "42", "title": "Романс", "artist": "Сплин"}

    without = client.post("/api/play", json=payload)
    assert without.status_code == 403
    assert without.json()["status"] == "failed"

    with_header = client.post("/api/play", json=payload, headers=CSRF)
    assert with_header.status_code == 200
    assert with_header.json()["status"] == "ok"


def test_logout_without_csrf_is_403(client):
    login(client)
    assert client.post("/api/auth/logout").status_code == 403
    # Сессия при этом жива: отклонили запрос, а не разлогинили.
    assert client.get("/api/likes").json()["tracks"] == []


def test_get_with_cookie_does_not_need_csrf(client):
    login(client)
    assert client.get("/api/likes").status_code == 200


def test_subsonic_credentials_do_not_need_csrf(client):
    """Клиенты с u/p не должны узнать о существовании CSRF-заголовка."""
    payload = {"id": "43", "title": "Выхода нет", "artist": "Сплин"}
    response = client.post("/api/play", params=params(), json=payload)
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_bearer_token_does_not_need_csrf(tmp_path, secret_key):
    client = TestClient(
        create_app(make_settings(tmp_path, secret_key, api_token=API_TOKEN)),
        base_url="https://testserver",
    )
    response = client.post(
        "/api/play",
        headers={"authorization": f"Bearer {API_TOKEN}"},
        json={"id": "44", "title": "Выхода нет"},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_rest_does_not_accept_session_cookie(client):
    """`/rest` живёт по контракту Subsonic: cookie там не способ входа."""
    login(client)
    # Только cookie — и `/rest` отвечает как раньше: «нет параметра u».
    assert code(client.get("/rest/ping.view")) == 10


def test_wrong_password_answers_like_unknown_user(client):
    wrong = login(client, password="nope")
    unknown = login(client, username="nobody")

    assert code(wrong) == 40
    assert code(unknown) == 40
    assert wrong.json()["subsonic-response"]["error"] == unknown.json()["subsonic-response"]["error"]


def test_login_requires_both_fields(client):
    response = client.post("/api/auth/login", json={"username": "", "password": ""})
    assert code(response) == 10


def test_login_does_not_create_session_on_failure(client, settings):
    login(client, password="nope")
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"] == 0


# --- лимит попыток --------------------------------------------------------


def test_login_attempts_are_limited(client):
    """Перебор пароля упирается в отказ, а не только в скорость scrypt."""
    for _ in range(10):
        assert code(login(client, password="nope")) == 40

    assert code(login(client, password="nope")) == 50
    # Даже верный пароль ждёт: иначе лимит обходится одной удачной попыткой.
    assert code(login(client)) == 50


def test_successful_login_resets_counter(client):
    for _ in range(5):
        assert code(login(client, password="nope")) == 40

    assert login(client).json()["subsonic-response"]["status"] == "ok"

    for _ in range(9):
        assert code(login(client, password="nope")) == 40


def test_limiter_window_expires():
    from app.limits import AttemptLimiter

    now = [0.0]
    limiter = AttemptLimiter(2, 60, clock=lambda: now[0])

    assert limiter.allow("bob") is True
    assert limiter.allow("bob") is True
    assert limiter.allow("bob") is False
    assert limiter.left("bob") == 0

    now[0] = 61.0
    assert limiter.left("bob") == 2
    assert limiter.allow("bob") is True


def test_limiter_forget_clears_key():
    from app.limits import AttemptLimiter

    limiter = AttemptLimiter(1, 60, clock=lambda: 0.0)
    assert limiter.allow("bob") is True
    assert limiter.allow("bob") is False
    limiter.forget("bob")
    assert limiter.allow("bob") is True


def test_limiter_does_not_grow_without_bound():
    from app.limits import AttemptLimiter

    limiter = AttemptLimiter(5, 60, max_keys=10, clock=lambda: 0.0)
    for index in range(100):
        limiter.allow(f"user-{index}")

    assert len(limiter._hits) <= 10
