"""«Не нравится»: постоянный запрет через `/rest/dislike`.

Проверяем не форму ответа, а поведение: запрет записывается один раз, снимается
отдельным методом, чужого человека не касается, а неизвестный трек — ошибка 70,
как у скроббла.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.main import create_app
from app.users import create_user, load_key

OWNER = "tester"
PASSWORD = "secret-pass"
OTHER = "viewer"
OTHER_PASSWORD = "viewer-pass"


def make_client(tmp_path, secret_key) -> tuple[TestClient, Settings]:
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user=OWNER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    app = create_app(settings)
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Band')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) VALUES('tr_1', 'ar_1', 'One', 200)"
        )
    return TestClient(app, base_url="https://testserver"), settings


def call(client: TestClient, method: str, track: str = "tr_1", user: str = OWNER, password: str = PASSWORD) -> dict:
    response = client.get(
        f"/rest/{method}",
        params={"u": user, "p": password, "v": "1.16.1", "c": "test", "f": "json", "id": track},
    )
    assert response.status_code == 200, response.text
    return response.json()["subsonic-response"]


def rows(settings: Settings) -> list[tuple[str, str]]:
    with connect(settings.db_path) as conn:
        return [
            (row["user_id"], row["track_id"])
            for row in conn.execute("SELECT user_id, track_id FROM dislikes ORDER BY user_id")
        ]


def test_dislike_is_recorded(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)

    assert call(client, "dislike")["status"] == "ok"

    assert rows(settings) == [("u_owner", "tr_1")]


def test_second_dislike_does_not_duplicate(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)

    call(client, "dislike")
    assert call(client, "dislike")["status"] == "ok"

    assert len(rows(settings)) == 1


def test_undislike_removes_the_ban(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)

    call(client, "dislike")
    assert call(client, "undislike")["status"] == "ok"

    assert rows(settings) == []


def test_undislike_without_a_ban_is_fine(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)

    assert call(client, "undislike")["status"] == "ok"

    assert rows(settings) == []


def test_unknown_track_is_song_not_found(tmp_path, secret_key):
    client, _ = make_client(tmp_path, secret_key)

    body = call(client, "dislike", track="tr_missing")

    assert body["status"] == "failed"
    assert body["error"]["code"] == 70


def test_missing_id_is_a_parameter_error(tmp_path, secret_key):
    client, _ = make_client(tmp_path, secret_key)

    response = client.get(
        "/rest/dislike", params={"u": OWNER, "p": PASSWORD, "v": "1.16.1", "c": "t", "f": "json"}
    )
    body = response.json()["subsonic-response"]

    assert body["status"] == "failed"
    assert body["error"]["code"] == 10


def test_dislike_needs_authentication(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)

    response = client.get("/rest/dislike", params={"id": "tr_1", "f": "json"})
    body = response.json()["subsonic-response"]

    assert body["status"] == "failed"
    assert rows(settings) == []


def test_dislike_belongs_to_the_person_who_pressed_it(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)
    with connect(settings.db_path) as conn:
        create_user(conn, load_key(secret_key), OTHER, OTHER_PASSWORD, role="user")

    call(client, "dislike", user=OTHER, password=OTHER_PASSWORD)
    assert len(rows(settings)) == 1
    assert rows(settings)[0][0] != "u_owner", "запрет записан на того, кто нажал"

    call(client, "dislike")
    owners = {track for user, track in rows(settings) if user == "u_owner"}
    assert owners == {"tr_1"}, "чужая ошибка не должна прятать музыку владельцу"
    assert len(rows(settings)) == 2
