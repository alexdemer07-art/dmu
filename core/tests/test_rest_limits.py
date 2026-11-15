"""Лимиты на `/rest`: перебор пароля не должен идти мимо счётчиков.

Веб-вход был ограничен с самого начала, а Subsonic-путь — нет, хотя пароль там
тот же. Здесь проверяется три вещи: после порога неверных попыток даже верный
пароль получает отказ, успешный вход счётчик сбрасывает, а `X-Forwarded-For`
читается только от доверенного прокси — иначе клиент назначал бы себе IP сам.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.limits import (
    DEFAULT_REST_LOGIN_LIMIT,
    TRUSTED_PROXIES,
    client_host,
)
from app.main import create_app

USER = "tester"
PASSWORD = "secret-pass"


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


def params(password: str = PASSWORD, user: str = USER) -> dict:
    return {"u": user, "p": password, "v": "1.15.0", "c": "test", "f": "json"}


def status(client, response) -> str:
    return response.json()["subsonic-response"]["status"]


def code(response) -> int:
    return response.json()["subsonic-response"]["error"]["code"]


def fail(client, times: int = DEFAULT_REST_LOGIN_LIMIT, *, user: str = USER) -> None:
    for _ in range(times):
        assert code(client.get("/rest/ping.view", params=params("wrong", user))) == 40


# --- счётчик --------------------------------------------------------------


def test_limit_matches_web(client):
    limiter = client.app.state.rest_login_limiter
    assert limiter.limit == DEFAULT_REST_LOGIN_LIMIT == client.app.state.login_limiter.limit


def test_correct_password_is_blocked_after_the_limit(client):
    fail(client)

    response = client.get("/rest/ping.view", params=params())

    assert status(client, response) == "failed"
    assert code(response) == 40
    assert "too many" in response.json()["subsonic-response"]["error"]["message"].lower()


def test_successful_requests_are_not_counted(client):
    """Tempus и воркер носят пароль в каждом запросе: их это не касается."""
    for _ in range(DEFAULT_REST_LOGIN_LIMIT * 2):
        assert status(client, client.get("/rest/ping.view", params=params())) == "ok"


def test_success_resets_the_counter(client):
    fail(client, times=DEFAULT_REST_LOGIN_LIMIT - 1)
    assert status(client, client.get("/rest/ping.view", params=params())) == "ok"

    # После успешного входа счётчик чист: снова есть полный запас попыток.
    fail(client, times=DEFAULT_REST_LOGIN_LIMIT - 1)
    assert status(client, client.get("/rest/ping.view", params=params())) == "ok"


def test_unknown_user_is_counted_too(client):
    """Иначе перебор логинов не упирался бы ни во что."""
    fail(client, times=DEFAULT_REST_LOGIN_LIMIT, user="no-such-user")

    assert code(client.get("/rest/ping.view", params=params(user="no-such-user"))) == 40


def test_token_auth_failures_are_counted(client):
    salt = "abc123"
    wrong = hashlib.md5(b"not-the-password" + salt.encode()).hexdigest()
    token_params = {"u": USER, "t": wrong, "s": salt, "v": "1.15.0", "c": "test", "f": "json"}
    for _ in range(DEFAULT_REST_LOGIN_LIMIT):
        assert code(client.get("/rest/ping.view", params=token_params)) == 40

    body = client.get("/rest/ping.view", params=params()).json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 40


def test_missing_parameters_are_not_counted(client):
    """Код 10 — это не попытка подбора, и он не должен запирать учётку."""
    for _ in range(DEFAULT_REST_LOGIN_LIMIT + 5):
        assert code(client.get("/rest/ping.view", params={"u": USER})) == 10

    assert status(client, client.get("/rest/ping.view", params=params())) == "ok"


def test_limit_does_not_touch_web_login(client):
    """Запирается путь `/rest`, а не человек: веб-вход живёт своим счётчиком."""
    fail(client)

    body = client.post(
        "/api/auth/login", json={"username": USER, "password": PASSWORD}
    ).json()

    assert body["subsonic-response"]["status"] == "ok"


# --- адрес клиента --------------------------------------------------------


@dataclass
class FakeRequest:
    """Минимальный дублёр запроса: `client_host` не зависит от FastAPI."""

    host: str | None = "203.0.113.9"
    headers: dict = field(default_factory=dict)

    @property
    def client(self):
        return None if self.host is None else type("C", (), {"host": self.host})()


def test_client_host_is_taken_from_the_connection_by_default():
    request = FakeRequest(host="203.0.113.9", headers={"x-forwarded-for": "198.51.100.7"})

    assert client_host(request) == "203.0.113.9", "чужой заголовок не должен подменять адрес"


def test_client_host_trusts_forwarded_header_from_proxy():
    for proxy in TRUSTED_PROXIES:
        request = FakeRequest(host=proxy, headers={"x-forwarded-for": "198.51.100.7, 10.0.0.1"})

        assert client_host(request) == "198.51.100.7", proxy


def test_client_host_without_anything():
    assert client_host(FakeRequest(host=None)) == "unknown"
    assert client_host(FakeRequest(host="127.0.0.1")) == "127.0.0.1"
    assert client_host(FakeRequest(host="127.0.0.1", headers={"x-forwarded-for": " "})) == "127.0.0.1"
