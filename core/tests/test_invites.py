"""Инвайты: создание, регистрация, одноразовость и единый ответ на плохой код.

Ключевое требование — не «работает», а «не рассказывает лишнего»:
недействительный, просроченный и уже использованный код отвечают одинаково,
а занятый логин неотличим от невалидного.
"""

from __future__ import annotations

import hashlib
import re
import threading

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import SCHEMA_VERSION, connect, init_db
from app.invites import (
    USERNAME_MESSAGE,
    USELESS_MESSAGE,
    consume_invite,
    create_invite,
    find_invite,
    invite_usable,
    revoke_invite,
)
from app.main import create_app
from app.security import decrypt_secret, load_key
from app.sessions import SESSION_COOKIE
from app.tools import invite as invite_cli
from app.users import OWNER_ID, owner_row

USER = "alice"
PASSWORD = "secret-pass"


def make_settings(tmp_path, secret_key) -> Settings:
    return Settings(
        db_path=tmp_path / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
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


def make_invite(settings, **kwargs) -> str:
    with connect(settings.db_path) as conn:
        _, code_value = create_invite(conn, OWNER_ID, **kwargs)
    return code_value


def register(client, code_value, username="bob", password="bob-password") -> object:
    return client.post(
        "/api/auth/register",
        json={"code": code_value, "username": username, "password": password},
    )


def test_open_registration_accepts_empty_code_when_enabled(tmp_path, secret_key):
    """Флаг `open_registration`: регистрация без кода — владелец решает сам."""
    import dataclasses

    settings = dataclasses.replace(make_settings(tmp_path, secret_key), open_registration=True)
    client = TestClient(create_app(settings), base_url="https://testserver")

    response = register(client, "", username="openuser")
    assert response.json()["subsonic-response"]["status"] == "ok"
    assert response.json()["subsonic-response"]["user"]["role"] == "user"


def test_open_registration_is_off_by_default(client):
    """Без флага пустой код — отдельный код 20: клиент по нему показывает поле кода."""
    response = register(client, "", username="openuser")
    assert code(response) == 20
    assert "код приглашения" in response.json()["subsonic-response"]["error"]["message"]


def invitation(settings, code_value) -> dict:
    """Строка инвайта «как в базе», без ручного знания id."""
    with connect(settings.db_path) as conn:
        row = find_invite(conn, code_value)
    return dict(row)


# --- создание ------------------------------------------------------------


def test_cli_creates_invite_and_prints_link(settings, capsys):
    create_app(settings)
    exit_code = invite_cli.main(
        [
            "--db",
            str(settings.db_path),
            "--ttl",
            "168",
            "--uses",
            "1",
            "--role",
            "user",
            "--base-url",
            "https://music.demerdxbx.ru",
        ]
    )
    assert exit_code == 0

    printed = capsys.readouterr().out
    match = re.search(r"Код:\s+(\S+)", printed)
    assert match, printed
    invite_code = match.group(1)
    assert f"https://music.demerdxbx.ru/invite/{invite_code}" in printed

    with connect(settings.db_path) as conn:
        row = conn.execute("SELECT * FROM invites").fetchone()

    # В базе только хеш: по дампу войти нельзя.
    assert row["code_hash"] == hashlib.sha256(invite_code.encode()).hexdigest()
    assert invite_code not in str(tuple(row))
    assert row["role"] == "user"
    assert row["max_uses"] == 1
    assert row["uses"] == 0
    assert row["expires_at"] is not None


def test_cli_ttl_zero_means_no_expiry(settings):
    create_app(settings)
    assert invite_cli.main(["--db", str(settings.db_path), "--ttl", "0"]) == 0

    with connect(settings.db_path) as conn:
        row = conn.execute("SELECT expires_at FROM invites").fetchone()
    assert row["expires_at"] is None


def test_cli_without_database_explains_itself(tmp_path, capsys):
    missing = tmp_path / "nope.db"
    assert invite_cli.main(["--db", str(missing)]) == 1
    assert "база не найдена" in capsys.readouterr().err


def test_cli_rejects_bad_use_count(settings, capsys):
    create_app(settings)
    assert invite_cli.main(["--db", str(settings.db_path), "--uses", "0"]) == 1
    assert "max_uses" in capsys.readouterr().err


# --- регистрация ---------------------------------------------------------


def test_register_creates_user_with_both_secrets(client, settings, secret_key):
    invite_code = make_invite(settings)

    response = register(client, invite_code)
    assert response.json()["subsonic-response"]["status"] == "ok"
    assert response.json()["subsonic-response"]["user"]["role"] == "user"

    with connect(settings.db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE username = 'bob'").fetchone()

    assert row["role"] == "user"
    assert row["password_hash"].startswith("scrypt$")
    assert "bob-password" not in row["subsonic_password_enc"]
    assert decrypt_secret(load_key(secret_key), row["subsonic_password_enc"]) == "bob-password"

    # Оба способа входа Subsonic работают сразу: и p, и t+s.
    assert client.get("/rest/ping.view", params=params(user="bob", password="bob-password")).json()[
        "subsonic-response"
    ]["status"] == "ok"
    token_params = {
        "u": "bob",
        "t": hashlib.md5(b"bob-password" + b"salt-1").hexdigest(),
        "s": "salt-1",
        "v": "1.15.0",
        "c": "test",
        "f": "json",
    }
    assert client.get("/rest/ping.view", params=token_params).json()["subsonic-response"][
        "status"
    ] == "ok"


def test_registered_user_can_sign_in_to_web(client, settings):
    invite_code = make_invite(settings)
    register(client, invite_code)

    response = client.post(
        "/api/auth/login", json={"username": "bob", "password": "bob-password"}
    )
    assert response.json()["subsonic-response"]["status"] == "ok"
    assert client.cookies.get(SESSION_COOKIE)
    assert client.get("/api/likes").json()["tracks"] == []


def test_registered_user_can_like_tracks(client, settings, secret_key):
    from app.users import create_user

    with connect(settings.db_path) as conn:
        create_user(conn, load_key(secret_key), "bob", "bob-password")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute("INSERT INTO albums(id, artist_id, name) VALUES('al_1', 'ar_1', 'Гранатовый')")
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title) VALUES('tr_1', 'al_1', 'ar_1', 'Романс')"
        )

    bob = params(user="bob", password="bob-password")
    assert client.get("/rest/star.view", params={**bob, "id": "tr_1"}).json()[
        "subsonic-response"
    ]["status"] == "ok"
    assert [track["id"] for track in client.get("/api/likes", params=bob).json()["tracks"]] == [
        "tr_1"
    ]


def test_invite_role_is_applied(client, settings):
    invite_code = make_invite(settings, role="owner")
    register(client, invite_code)

    with connect(settings.db_path) as conn:
        rows = conn.execute("SELECT username, role FROM users ORDER BY created_at").fetchall()
    assert {row["username"]: row["role"] for row in rows}["bob"] == "owner"


def test_invite_use_count_grows(client, settings):
    invite_code = make_invite(settings, max_uses=2)
    assert register(client, invite_code, username="bob").json()["subsonic-response"]["status"] == "ok"
    assert register(client, invite_code, username="carol").json()["subsonic-response"]["status"] == "ok"

    assert invitation(settings, invite_code)["uses"] == 2


# --- плохие инвайты ------------------------------------------------------


def test_single_use_invite_cannot_be_reused(client, settings):
    invite_code = make_invite(settings)
    assert register(client, invite_code, username="bob").json()["subsonic-response"]["status"] == "ok"

    second = register(client, invite_code, username="carol")
    assert code(second) == 10
    assert second.json()["subsonic-response"]["error"]["message"] == USELESS_MESSAGE

    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] == 2


def test_expired_invite_rejected(client, settings):
    invite_code = make_invite(settings, ttl_hours=-1)
    response = register(client, invite_code)
    assert code(response) == 10
    assert response.json()["subsonic-response"]["error"]["message"] == USELESS_MESSAGE


def test_revoked_invite_rejected(client, settings):
    invite_code = make_invite(settings)
    with connect(settings.db_path) as conn:
        assert revoke_invite(conn, find_invite(conn, invite_code)["id"]) is True

    response = register(client, invite_code)
    assert code(response) == 10
    assert response.json()["subsonic-response"]["error"]["message"] == USELESS_MESSAGE


def test_unknown_code_rejected(client):
    response = register(client, "x" * 32)
    assert code(response) == 10
    assert response.json()["subsonic-response"]["error"]["message"] == USELESS_MESSAGE


def test_garbage_code_does_not_crash(client):
    # Пустой код — отдельный случай (сервер просит приглашение, код 20):
    # см. test_open_registration_is_off_by_default.
    for bad in ("../../etc/passwd", "короче", "a b c", "!" * 40):
        assert code(register(client, bad)) == 10, bad


def test_all_bad_invites_look_the_same(client, settings):
    """Пустой ответ: просроченный, использованный и выдуманный код неразличимы."""
    expired = make_invite(settings, ttl_hours=-1)
    single = make_invite(settings)
    register(client, single, username="bob")

    bodies = [
        register(client, expired, username="carol").json(),
        register(client, single, username="dave").json(),
        register(client, "y" * 32, username="erin").json(),
    ]
    assert bodies[0] == bodies[1] == bodies[2]


# --- валидация полей -----------------------------------------------------


def test_taken_username_looks_like_invalid_username(client, settings):
    """Занятый логин не должен подтверждать, что такая учётка существует."""
    taken = register(client, make_invite(settings), username=USER)
    invalid = register(client, make_invite(settings), username="a")

    assert code(taken) == code(invalid) == 10
    assert taken.json() == invalid.json()
    assert taken.json()["subsonic-response"]["error"]["message"] == USERNAME_MESSAGE


def test_taken_username_does_not_burn_invite(client, settings):
    invite_code = make_invite(settings)
    assert code(register(client, invite_code, username=USER)) == 10
    assert invitation(settings, invite_code)["uses"] == 0

    # Тот же инвайт ещё работает — с другим логином.
    assert register(client, invite_code, username="bob").json()["subsonic-response"][
        "status"
    ] == "ok"


@pytest.mark.parametrize(
    "username",
    ["", "ab", "a" * 33, "боб", "with space", "semi;colon", "quote'", "dot.name"],
)
def test_invalid_usernames_rejected(client, settings, username):
    invite_code = make_invite(settings)
    assert code(register(client, invite_code, username=username)) == 10
    assert invitation(settings, invite_code)["uses"] == 0, "кривой логин не тратит инвайт"


@pytest.mark.parametrize("password", ["", "changeme", "CHANGEME", "short", "   "])
def test_weak_passwords_rejected(client, settings, password):
    invite_code = make_invite(settings)
    assert code(register(client, invite_code, password=password)) == 10
    assert invitation(settings, invite_code)["uses"] == 0


def test_username_is_trimmed(client, settings):
    invite_code = make_invite(settings)
    assert register(client, invite_code, username="  bob  ").json()["subsonic-response"][
        "status"
    ] == "ok"

    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT username FROM users WHERE username = 'bob'").fetchone()


def test_invite_code_is_trimmed(client, settings):
    invite_code = make_invite(settings)
    assert register(client, f"  {invite_code}  ").json()["subsonic-response"]["status"] == "ok"


# --- атомарность ---------------------------------------------------------


def test_consume_invite_is_atomic(settings):
    """Восемь потоков не могут истратить одну одноразовую ссылку дважды."""
    create_app(settings)
    invite_code = make_invite(settings)

    with connect(settings.db_path) as conn:
        invite_id = find_invite(conn, invite_code)["id"]

    results: list[bool] = []
    lock = threading.Lock()

    def try_consume() -> None:
        with connect(settings.db_path) as conn:
            allowed = consume_invite(conn, invite_id)
        with lock:
            results.append(allowed)

    threads = [threading.Thread(target=try_consume) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results.count(True) == 1, results
    assert invitation(settings, invite_code)["uses"] == 1


def test_invite_usable_helper():
    row = {"revoked_at": None, "uses": 0, "max_uses": 1, "expires_at": None}
    assert invite_usable(row) is True
    assert invite_usable({**row, "uses": 1}) is False
    assert invite_usable({**row, "revoked_at": "2026-01-01 00:00:00"}) is False
    assert invite_usable({**row, "expires_at": "2000-01-01 00:00:00"}) is False
    assert invite_usable(None) is False


# --- страница и миграция -------------------------------------------------


def test_invite_page_is_public_html(client):
    response = client.get("/invite/" + "a" * 32)
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "Регистрация" in response.text
    assert "/_next/static/" in response.text


def test_invite_page_is_served_for_any_code(client):
    """Существование инвайта по странице не проверяется: код читает скрипт."""
    for path in ("/invite/" + "b" * 32, "/invite/nonsense"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "Регистрация" in response.text, path


def test_static_files_still_work(client):
    """Маршрут инвайта не должен перехватить `/` и статику веба."""
    assert "<title>DMU</title>" in client.get("/").text
    assert client.get("/manifest.webmanifest").status_code == 200


def test_registration_does_not_require_auth(client, settings):
    """Ни `u`, ни Bearer, ни cookie: у человека только ссылка."""
    invite_code = make_invite(settings)
    response = client.post(
        "/api/auth/register",
        json={"code": invite_code, "username": "bob", "password": "bob-password"},
    )
    assert response.status_code == 200


def test_migration_v5_creates_invites(tmp_path, secret_key):
    """База v4 (без инвайтов) доводится до v5 при старте, а не падает на запросе."""
    db_path = tmp_path / "dmu.db"
    init_db(db_path)

    with connect(db_path) as conn:
        conn.execute("DROP TABLE invites")
        conn.execute("PRAGMA user_version = 4")

    init_db(db_path)

    with connect(db_path) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        columns = {row[1] for row in conn.execute("PRAGMA table_info(invites)")}

    assert version == SCHEMA_VERSION
    assert {"id", "code_hash", "created_by", "role", "max_uses", "uses", "expires_at"} <= columns


def test_owner_row_exists_for_created_invite(settings):
    create_app(settings)
    make_invite(settings)
    with connect(settings.db_path) as conn:
        assert owner_row(conn)["id"] == OWNER_ID


def test_register_attempts_are_limited(client):
    """Перебор кодов приглашений тоже должен упираться в отказ."""
    for _ in range(30):
        assert code(register(client, "z" * 32, username="bob")) == 10

    assert code(register(client, "z" * 32, username="bob")) == 50
