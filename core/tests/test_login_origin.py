"""Login-CSRF: вход и регистрация проверяют `Origin`/`Referer`.

Почему не `X-DMU-CSRF`: до входа cookie ещё нет, значит и требовать заголовок
не с чего — форма логина ходит без сессии. Но браузер сам прикладывает `Origin`
к POST, и по нему видно, чья страница отправила форму. Клиенты без заголовка
(curl, мобильный, воркер) не блокируются: им этот заголовок никто не обещал.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.invites import create_invite, find_invite, invite_usable
from app.main import create_app
from app.users import OWNER_ID, user_by_username

USER = "alice"
PASSWORD = "secret-pass"
PUBLIC_URL = "https://music.example.test"

LOGIN = {"username": USER, "password": PASSWORD}


@pytest.fixture()
def settings(tmp_path, secret_key) -> Settings:
    return Settings(
        db_path=tmp_path / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
        public_url=PUBLIC_URL,
    )


@pytest.fixture()
def client(settings) -> TestClient:
    return TestClient(create_app(settings))


def make_invite(settings) -> str:
    with connect(settings.db_path) as conn:
        _, code_value = create_invite(conn, OWNER_ID)
    return code_value


def invite_row(settings, code_value) -> dict:
    with connect(settings.db_path) as conn:
        return dict(find_invite(conn, code_value))


def login(client, *, origin=None, referer=None):
    headers = {}
    if origin is not None:
        headers["origin"] = origin
    if referer is not None:
        headers["referer"] = referer
    return client.post("/api/auth/login", json=LOGIN, headers=headers)


def register(client, code_value, *, origin=None, referer=None):
    headers = {}
    if origin is not None:
        headers["origin"] = origin
    if referer is not None:
        headers["referer"] = referer
    return client.post(
        "/api/auth/register",
        json={"code": code_value, "username": "bob", "password": "bob-password"},
        headers=headers,
    )


# --- вход -----------------------------------------------------------------


def test_login_from_foreign_origin_is_forbidden(client):
    response = login(client, origin="https://evil.example")

    assert response.status_code == 403
    assert "error" in response.json()
    # Никакой сессии: иначе защита выглядела бы как успех.
    assert "set-cookie" not in response.headers


def test_login_from_own_public_url(client):
    response = login(client, origin=PUBLIC_URL)

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"
    # Проверяем, что пароль здесь настоящий: cookie выдана.
    assert "set-cookie" in response.headers


def test_login_from_request_host(client):
    """Адрес запроса — тоже свой: иначе локальная разработка была бы невозможна."""
    response = client.post(
        "/api/auth/login", json=LOGIN, headers={"origin": "http://testserver"}
    )
    assert response.status_code == 200


def test_login_without_origin_is_allowed(client):
    """curl и мобильный клиент заголовок не шлют — их это не касается."""
    response = login(client)

    assert response.status_code == 200
    assert "set-cookie" in response.headers


def test_login_with_own_referer(client):
    response = login(client, referer=f"{PUBLIC_URL}/?invite=abc")

    assert response.status_code == 200


def test_login_with_foreign_referer_is_forbidden(client):
    response = login(client, referer="https://evil.example/steal")

    assert response.status_code == 403


def test_login_with_null_origin_is_forbidden(client):
    """`Origin: null` — песочница или file://: своего адреса у такой страницы нет."""
    response = login(client, origin="null")

    assert response.status_code == 403


def test_login_rejects_before_touching_password(client):
    """Отказ дешевле проверки пароля: чужой origin не должен даже считаться попыткой."""
    response = login(client, origin="https://evil.example")

    assert response.status_code == 403
    body = response.json()
    # Subsonic-конверта тут нет: это честный HTTP 403, а не «ошибка входа».
    assert "subsonic-response" not in body


# --- регистрация ----------------------------------------------------------


def test_register_from_foreign_origin_is_forbidden(settings, client):
    code_value = make_invite(settings)

    response = register(client, code_value, origin="https://evil.example")

    assert response.status_code == 403
    # Инвайт не израсходован: чужая страница не должна сжигать ссылку.
    with connect(settings.db_path) as conn:
        assert invite_usable(find_invite(conn, code_value))
        assert user_by_username(conn, "bob") is None


def test_register_from_own_origin_works(settings, client):
    code_value = make_invite(settings)

    response = register(client, code_value, origin=PUBLIC_URL)

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"
    assert invite_row(settings, code_value)["uses"] == 1


def test_register_without_origin_works(settings, client):
    code_value = make_invite(settings)

    response = register(client, code_value)

    assert response.status_code == 200
