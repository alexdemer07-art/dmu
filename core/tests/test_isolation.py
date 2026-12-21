"""Изоляция данных: пользователь B не видит того, что принадлежит A.

Это тест-матрица, а не набор историй: на каждый ресурс, где есть `user_id`,
проверяется, что чужой запрос получает пусто, 403/50/70 — но не данные A.
Каталог при этом общий: треки, альбомы и исполнители видны всем, личное — нет.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.main import create_app
from app.security import load_key
from app.users import OWNER_ID, create_user

ALICE = "alice"
ALICE_PASSWORD = "secret-pass"
BOB = "bob"
BOB_PASSWORD = "bob-password"

# `/rest/stream` умеет откат в интернет-источник: здесь он подменён отказом,
# иначе проверки изоляции тянули бы `yt-dlp`.
pytestmark = pytest.mark.usefixtures("no_server_source")


def make_settings(tmp_path, secret_key) -> Settings:
    return Settings(
        db_path=tmp_path / "dmu.db",
        user=ALICE,
        password=ALICE_PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )


@pytest.fixture()
def settings(tmp_path, secret_key) -> Settings:
    return make_settings(tmp_path, secret_key)


@pytest.fixture()
def client(settings, secret_key) -> TestClient:
    app = create_app(settings)
    with connect(settings.db_path) as conn:
        create_user(conn, load_key(secret_key), BOB, BOB_PASSWORD)
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute(
            "INSERT INTO albums(id, artist_id, name, year) VALUES('al_1', 'ar_1', 'Гранатовый', 1998)"
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES('tr_1', 'al_1', 'ar_1', 'Романс', 200)"
        )
    return TestClient(app, base_url="https://testserver")


def auth(user=ALICE) -> dict:
    password = ALICE_PASSWORD if user == ALICE else BOB_PASSWORD
    return {"u": user, "p": password, "v": "1.15.0", "c": "test", "f": "json"}


def code(response) -> int:
    return response.json()["subsonic-response"]["error"]["code"]


def like(client, user=ALICE, track_id="tr_1") -> object:
    return client.get("/rest/star.view", params={**auth(user), "id": track_id})


# --- лайки и история ------------------------------------------------------


def test_other_user_sees_no_likes(client):
    like(client)

    assert [track["id"] for track in client.get("/api/likes", params=auth()).json()["tracks"]] == [
        "tr_1"
    ]
    assert client.get("/api/likes", params=auth(BOB)).json()["tracks"] == []
    assert client.get("/rest/getStarred2.view", params=auth(BOB)).json()["subsonic-response"][
        "starred2"
    ]["song"] == []


def test_unstar_does_not_touch_other_users_like(client):
    like(client)
    client.get("/rest/unstar.view", params={**auth(BOB), "id": "tr_1"})

    with connect(client.app.state.settings.db_path) as conn:
        owners = {row["user_id"] for row in conn.execute("SELECT user_id FROM likes")}
    assert owners == {OWNER_ID}


def test_import_likes_are_personal(client):
    payload = {"id": "42", "title": "Романс", "artist": "Сплин"}
    assert client.post(
        "/api/import/commit", params=auth(), json={"tracks": [payload]}
    ).json()["status"] == "ok"

    assert [t["id"] for t in client.get("/api/likes", params=auth()).json()["tracks"]] == [
        "tr_42"
    ]
    assert client.get("/api/likes", params=auth(BOB)).json()["tracks"] == []


def test_scrobble_writes_own_user_and_history_is_not_exposed(client, settings):
    client.get("/rest/scrobble.view", params={**auth(), "id": "tr_1"})

    with connect(settings.db_path) as conn:
        owners = {row["user_id"] for row in conn.execute("SELECT user_id FROM plays")}
    assert owners == {OWNER_ID}

    # Чужой истории нет ни в одном ответе: эндпоинта истории пока нет вовсе.
    body = client.get("/api/likes", params=auth(BOB)).text
    assert "plays" not in body


# --- каталог общий, личное — нет -----------------------------------------


def test_catalog_is_shared_but_stars_are_personal(client):
    like(client)

    album = client.get("/rest/getAlbum.view", params={**auth(BOB), "id": "al_1"}).json()[
        "subsonic-response"
    ]["album"]
    assert [song["id"] for song in album["song"]] == ["tr_1"]
    assert album["song"][0]["starred"] is None

    own = client.get("/rest/getAlbum.view", params={**auth(), "id": "al_1"}).json()[
        "subsonic-response"
    ]["album"]
    assert own["song"][0]["starred"] is not None


def test_random_songs_and_search_mark_only_own_stars(client):
    like(client)

    for path in ("getRandomSongs.view", "search3.view"):
        params = {**auth(BOB), "query": "Романс", "size": 50}
        songs = client.get(f"/rest/{path}", params=params).json()["subsonic-response"]
        songs = songs.get("randomSongs") or songs.get("searchResult3")
        assert all(song["starred"] is None for song in songs["song"]), path


def test_stream_of_unknown_track_is_70(client):
    assert code(client.get("/rest/stream.view", params={**auth(BOB), "id": "tr_nope"})) == 70


# --- то, чего ещё нет ----------------------------------------------------


def test_playlists_and_devices_are_not_exposed(client, settings):
    """API плейлистов и устройств нет — и значит чужое через него не уходит."""
    with connect(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO playlists(id, user_id, name) VALUES('pl_1', ?, 'Личное A')", (OWNER_ID,)
        )
        conn.execute(
            "INSERT INTO devices(id, user_id, name) VALUES('dv_1', ?, 'Телефон A')", (OWNER_ID,)
        )

    for path in ("/api/playlists", "/api/devices"):
        assert client.get(path, params=auth(BOB)).status_code == 404, path

    # Subsonic-заглушка пустая и одинаковая для всех: имён чужих плейлистов там нет.
    for user in (ALICE, BOB):
        body = client.get("/rest/getPlaylists.view", params=auth(user)).text
        assert "Личное A" not in body
        assert "Телефон A" not in body
