"""Пользователи: два секрета на человека, вход паролем и токеном, роли.

Ключевое отличие Subsonic от всего остального: клиент присылает
`t = md5(пароль + соль)` и никогда не присылает сам пароль. Проверить это можно
только зная пароль обратимо, поэтому у пользователя два секрета: scrypt-хеш для
веба и AES-GCM шифр для Subsonic.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.main import create_app
from app.security import decrypt_secret, load_key
from app.users import OWNER_ID, create_user, owner_row, set_password

USER = "alice"
PASSWORD = "secret-pass"
API_TOKEN = "service-token"


def settings_for(tmp_path, secret_key, *, user=USER, password=PASSWORD, api_token=None) -> Settings:
    return Settings(
        db_path=tmp_path / "dmu.db",
        user=user,
        password=password,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
        api_token=api_token,
    )


@pytest.fixture()
def settings(tmp_path, secret_key) -> Settings:
    return settings_for(tmp_path, secret_key)


@pytest.fixture()
def client(settings) -> TestClient:
    return TestClient(create_app(settings))


def params(password=PASSWORD, user=USER, **extra) -> dict:
    base = {"u": user, "p": password, "v": "1.15.0", "c": "test", "f": "json"}
    base.update(extra)
    return base


def token_params(password=PASSWORD, user=USER, salt="salt-1") -> dict:
    return {
        "u": user,
        "t": hashlib.md5((password + salt).encode()).hexdigest(),
        "s": salt,
        "v": "1.15.0",
        "c": "test",
        "f": "json",
    }


def code(response) -> int:
    return response.json()["subsonic-response"]["error"]["code"]


def add_track(db_path, track_id="tr_1", title="Романс") -> str:
    with connect(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute(
            "INSERT OR IGNORE INTO albums(id, artist_id, name) VALUES('al_1', 'ar_1', 'Гранатовый')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO tracks(id, album_id, artist_id, title) VALUES(?, 'al_1', 'ar_1', ?)",
            (track_id, title),
        )
    return track_id


# --- bootstrap ------------------------------------------------------------


def test_bootstrap_creates_owner_with_both_secrets(settings, secret_key):
    create_app(settings)

    with connect(settings.db_path) as conn:
        row = owner_row(conn)
        users = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]

    assert users == 1
    assert row["id"] == OWNER_ID
    assert row["username"] == USER
    assert row["role"] == "owner"
    assert row["password_hash"].startswith("scrypt$")
    # Пароль лежит зашифрованным, а не открытым текстом, и расшифровывается ключом.
    assert PASSWORD not in row["subsonic_password_enc"]
    assert decrypt_secret(load_key(secret_key), row["subsonic_password_enc"]) == PASSWORD


def test_second_start_ignores_env_password(settings, secret_key, caplog):
    """DMU_PASSWORD — это «пароль первого запуска», а не текущий пароль пользователя."""
    TestClient(create_app(settings))
    caplog.clear()

    changed = dataclasses.replace(settings, password="новый")
    with caplog.at_level(logging.WARNING, logger="dmu.core.users"):
        client = TestClient(create_app(changed))

    warnings = [record for record in caplog.records if record.name == "dmu.core.users"]
    assert len(warnings) == 1, "ровно одно предупреждение, а не по одному на запрос"
    assert "не используются" in warnings[0].getMessage()

    assert (
        client.get("/rest/ping.view", params=params()).json()["subsonic-response"]["status"]
        == "ok"
    )
    assert code(client.get("/rest/ping.view", params=params(password="новый"))) == 40


def test_missing_key_with_existing_users_fails_loudly(settings, secret_key):
    create_app(settings)

    with pytest.raises(RuntimeError, match="DMU_SECRET_KEY"):
        create_app(
            Settings(
                db_path=settings.db_path,
                user=USER,
                password=PASSWORD,
                host="127.0.0.1",
                port=8080,
                secret_key=None,
            )
        )


def test_bootstrap_refuses_placeholder_password(tmp_path, secret_key):
    """`changeme` знает любой, кто открыл README, — владельца с ним не заводим."""
    for placeholder in ("changeme", "CHANGEME", "", "   "):
        with pytest.raises(RuntimeError, match="DMU_PASSWORD") as error:
            create_app(settings_for(tmp_path, secret_key, password=placeholder))

        text = str(error.value)
        # В ошибке есть готовая команда генерации и путь смены пароля.
        assert "secrets.token_hex" in text
        assert "app.tools.passwd --user" in text

    with connect(tmp_path / "dmu.db") as conn:
        users = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
    assert users == 0, "недоделанного владельца в базе не осталось"


def test_existing_owner_is_not_blocked_by_placeholder_env_password(settings, secret_key):
    """Владелец уже есть — DMU_PASSWORD не используется, и его значение не мешает."""
    TestClient(create_app(settings))

    changed = dataclasses.replace(settings, password="changeme")
    client = TestClient(create_app(changed))

    assert (
        client.get("/rest/ping.view", params=params()).json()["subsonic-response"]["status"]
        == "ok"
    )


def test_set_password_rejects_unknown_user(settings, secret_key):
    """Опечатка в id не должна выглядеть как успешная смена пароля."""
    create_app(settings)

    with connect(settings.db_path) as conn, pytest.raises(ValueError, match="не найден"):
        set_password(conn, load_key(secret_key), "u_nobody", "какой-то-пароль")


def test_set_password_rejects_empty_password(settings, secret_key):
    create_app(settings)

    with connect(settings.db_path) as conn, pytest.raises(ValueError, match="пуст"):
        set_password(conn, load_key(secret_key), OWNER_ID, "")


# --- вход ---------------------------------------------------------------


def test_login_with_password(client):
    body = client.get("/rest/ping.view", params=params()).json()["subsonic-response"]
    assert body["status"] == "ok"


def test_login_with_token_and_salt(client):
    body = client.get("/rest/ping.view", params=token_params()).json()["subsonic-response"]
    assert body["status"] == "ok"


def test_login_is_case_insensitive_by_username(client):
    body = client.get("/rest/ping.view", params=params(user="ALICE")).json()["subsonic-response"]
    assert body["status"] == "ok"


def test_wrong_password_is_code_40(client):
    assert code(client.get("/rest/ping.view", params=params(password="nope"))) == 40


def test_wrong_token_is_code_40(client):
    bad = token_params()
    bad["t"] = hashlib.md5(b"other" + b"salt-1").hexdigest()
    assert code(client.get("/rest/ping.view", params=bad)) == 40


def test_unknown_user_looks_like_wrong_password(client):
    unknown = client.get("/rest/ping.view", params=params(user="bob"))
    wrong = client.get("/rest/ping.view", params=params(password="nope"))

    assert code(unknown) == 40
    # Одинаковый ответ: клиент не должен выяснять, существует ли учётка.
    assert (
        unknown.json()["subsonic-response"]["error"]["message"]
        == wrong.json()["subsonic-response"]["error"]["message"]
    )


def test_disabled_user_cannot_log_in(client, settings):
    with connect(settings.db_path) as conn:
        conn.execute("UPDATE users SET disabled_at = datetime('now') WHERE id = ?", (OWNER_ID,))

    assert code(client.get("/rest/ping.view", params=params())) == 40
    assert code(client.get("/rest/ping.view", params=token_params())) == 40


def test_user_without_subsonic_password_gets_code_50(client, settings, secret_key):
    with connect(settings.db_path) as conn:
        bob = create_user(conn, load_key(secret_key), "bob", "bob-pass")
        conn.execute("UPDATE users SET subsonic_password_enc = NULL WHERE id = ?", (bob.user_id,))

    # Паролем — можно, токеном — нет: проверять t нечем.
    assert client.get("/rest/ping.view", params=params(user="bob", password="bob-pass")).json()[
        "subsonic-response"
    ]["status"] == "ok"
    assert code(client.get("/rest/ping.view", params=token_params(user="bob", password="bob-pass"))) == 50


def test_password_change_keeps_both_secrets_in_sync(settings, secret_key):
    client = TestClient(create_app(settings))

    # Сначала входим старым паролем: он попадёт в кеш проверки.
    assert client.get("/rest/ping.view", params=params()).json()["subsonic-response"][
        "status"
    ] == "ok"

    with connect(settings.db_path) as conn:
        set_password(conn, load_key(secret_key), OWNER_ID, "новый-пароль")

    assert client.get("/rest/ping.view", params=params(password="новый-пароль")).json()[
        "subsonic-response"
    ]["status"] == "ok"
    assert client.get("/rest/ping.view", params=token_params(password="новый-пароль")).json()[
        "subsonic-response"
    ]["status"] == "ok"
    # Кеш не должен пускать старым паролем после смены.
    assert code(client.get("/rest/ping.view", params=params())) == 40


def test_password_change_revokes_live_sessions(settings, secret_key):
    """Смена пароля выкидывает всех: иначе утёкший пароль «менять» бесполезно."""
    client = TestClient(create_app(settings), base_url="https://testserver")
    login = client.post("/api/auth/login", json={"username": USER, "password": PASSWORD})
    assert login.status_code == 200
    assert client.get("/api/likes").status_code == 200, "сессия работает до смены"

    with connect(settings.db_path) as conn:
        set_password(conn, load_key(secret_key), OWNER_ID, "новый-пароль")

    after = client.get("/api/likes")
    body = after.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] in (10, 40)


def test_disable_takes_effect_without_restart(client, settings):
    """Отключение проверяется до кеша пароля: успешный вход его не обходит."""
    assert client.get("/rest/ping.view", params=params()).json()["subsonic-response"][
        "status"
    ] == "ok"

    with connect(settings.db_path) as conn:
        conn.execute("UPDATE users SET disabled_at = datetime('now') WHERE id = ?", (OWNER_ID,))

    assert code(client.get("/rest/ping.view", params=params())) == 40


# --- две учётки -----------------------------------------------------------


def test_each_user_has_own_likes_and_history(client, settings, secret_key):
    track_id = add_track(settings.db_path)

    with connect(settings.db_path) as conn:
        bob = create_user(conn, load_key(secret_key), "bob", "bob-pass")

    # alice ставит лайк и слушает через Subsonic.
    assert client.get("/rest/star.view", params=params(id=track_id)).json()[
        "subsonic-response"
    ]["status"] == "ok"
    client.get("/rest/scrobble.view", params=params(id=track_id))

    # bob — то же самое, но со своей учётки.
    client.get("/rest/star.view", params=params(user="bob", password="bob-pass", id=track_id))
    client.get("/rest/scrobble.view", params=params(user="bob", password="bob-pass", id=track_id))

    with connect(settings.db_path) as conn:
        likes = {
            row["user_id"]
            for row in conn.execute("SELECT user_id FROM likes WHERE track_id = ?", (track_id,))
        }
        plays = {
            row["user_id"]
            for row in conn.execute("SELECT user_id FROM plays WHERE track_id = ?", (track_id,))
        }
        alice_id = owner_row(conn)["id"]

    assert likes == {alice_id, bob.user_id}
    assert plays == {alice_id, bob.user_id}

    # Каждый видит в списке только своё.
    assert len(client.get("/api/likes", params=params()).json()["tracks"]) == 1
    assert len(client.get("/api/likes", params=params(user="bob", password="bob-pass")).json()["tracks"]) == 1

    # И снятие лайка не трогает чужой.
    client.delete(f"/api/want/{track_id}", params=params(user="bob", password="bob-pass"))
    with connect(settings.db_path) as conn:
        left = {
            row["user_id"]
            for row in conn.execute("SELECT user_id FROM likes WHERE track_id = ?", (track_id,))
        }
    assert left == {alice_id}

    # Звёздочки в ответах Subsonic тоже личные.
    bob_starred = client.get(
        "/rest/getStarred2.view", params=params(user="bob", password="bob-pass")
    ).json()["subsonic-response"]["starred2"]["song"]
    alice_starred = client.get("/rest/getStarred2.view", params=params()).json()[
        "subsonic-response"
    ]["starred2"]["song"]
    assert (len(bob_starred), len(alice_starred)) == (0, 1)


def test_want_writes_like_and_job_for_that_user(client, settings):
    payload = {"id": "42", "title": "Романс", "artist": "Сплин", "album": "Гранатовый"}
    created = client.post("/api/want", params=params(), json=payload).json()

    with connect(settings.db_path) as conn:
        like = conn.execute(
            "SELECT user_id FROM likes WHERE track_id = ?", (created["track_id"],)
        ).fetchone()
        job = conn.execute("SELECT user_id FROM jobs WHERE kind = 'download'").fetchone()

    assert like["user_id"] == OWNER_ID
    assert job["user_id"] == OWNER_ID


def test_api_token_acts_as_owner(tmp_path, secret_key):
    """Сервисный токен — это владелец: иначе его записи некуда привязать."""
    settings = settings_for(tmp_path, secret_key, api_token=API_TOKEN)
    client = TestClient(create_app(settings))

    payload = {"id": "43", "title": "Выхода нет", "artist": "Сплин"}
    response = client.post(
        "/api/want",
        params={"v": "1.15.0", "c": "worker", "f": "json"},
        headers={"authorization": f"Bearer {API_TOKEN}"},
        json=payload,
    )
    assert response.json()["status"] == "ok"

    with connect(settings.db_path) as conn:
        like = conn.execute("SELECT user_id FROM likes").fetchone()
        owner = owner_row(conn)

    assert like["user_id"] == owner["id"]
    assert owner["id"] == OWNER_ID


def test_wrong_api_token_rejected(tmp_path, secret_key):
    client = TestClient(create_app(settings_for(tmp_path, secret_key, api_token=API_TOKEN)))

    response = client.get(
        "/api/likes",
        params={"v": "1.15.0", "c": "worker", "f": "json"},
        headers={"authorization": "Bearer not-the-token"},
    )
    assert code(response) == 40


def test_api_token_does_not_revive_disabled_owner(tmp_path, secret_key):
    """`disabled_at` — это про человека, а не про способ входа."""
    settings = settings_for(tmp_path, secret_key, api_token=API_TOKEN)
    client = TestClient(create_app(settings))

    with connect(settings.db_path) as conn:
        conn.execute("UPDATE users SET disabled_at = datetime('now') WHERE id = ?", (OWNER_ID,))

    response = client.get(
        "/api/likes",
        params={"v": "1.15.0", "c": "worker", "f": "json"},
        headers={"authorization": f"Bearer {API_TOKEN}"},
    )

    assert code(response) == 40
