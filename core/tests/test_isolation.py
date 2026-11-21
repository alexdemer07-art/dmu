"""Изоляция данных: пользователь B не видит того, что принадлежит A.

Это тест-матрица, а не набор историй: на каждый ресурс, где есть `user_id`,
проверяется, что чужой запрос получает пусто, 403/50/70 — но не данные A.
Каталог при этом общий: треки, альбомы и исполнители видны всем, личное — нет.

Отдельная часть — `share_scope`: чужой узел сети виден только если владелец
разрешил. `private`-узел не должен всплывать ни списком пиров, ни в счётчиках,
ни в `stream`.
"""

from __future__ import annotations

import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.main import create_app
from app.routes import media
from app.security import load_key
from app.sharing import peer_visible
from app.users import OWNER_ID, create_user

ALICE = "alice"
ALICE_PASSWORD = "secret-pass"
BOB = "bob"
BOB_PASSWORD = "bob-password"
PEER_TTL = 180
ENDPOINT = "https://peer.example:9100"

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
        peer_ttl_seconds=PEER_TTL,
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


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def register_peer(client, user=ALICE, scope=None, name="alice-pc", tunnel=None) -> dict:
    payload = {"name": name, "endpoint": ENDPOINT}
    if tunnel:
        payload["tunnel_url"] = tunnel
    peer = client.post("/api/network/register", params=auth(user), json=payload).json()
    if scope is not None:
        with connect(client.app.state.settings.db_path) as conn:
            conn.execute(
                "UPDATE peers SET share_scope = ? WHERE id = ?", (scope, peer["peer_id"])
            )
    return peer


def share(client, peer: dict, blobs, user=ALICE) -> object:
    return client.post(
        f"/api/network/{peer['peer_id']}/have",
        params=auth(user),
        headers={"x-peer-secret": peer["peer_secret"]},
        json={"blobs": blobs, "endpoint": ENDPOINT, "full": True},
    )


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


def test_unwant_does_not_touch_other_users_like(client):
    like(client)
    client.delete("/api/want/tr_1", params=auth(BOB))

    assert [track["id"] for track in client.get("/api/likes", params=auth()).json()["tracks"]] == [
        "tr_1"
    ]


def test_scrobble_writes_own_user_and_history_is_not_exposed(client, settings):
    client.get("/rest/scrobble.view", params={**auth(), "id": "tr_1"})

    with connect(settings.db_path) as conn:
        owners = {row["user_id"] for row in conn.execute("SELECT user_id FROM plays")}
    assert owners == {OWNER_ID}

    # Чужой истории нет ни в одном ответе: эндпоинта истории пока нет вовсе.
    body = client.get("/api/likes", params=auth(BOB)).text
    assert "plays" not in body


# --- задания -------------------------------------------------------------


def test_jobs_are_private(client):
    created = client.post(
        "/api/want", params=auth(), json={"id": "42", "title": "Романс", "artist": "Сплин"}
    ).json()
    job_id = client.get("/api/jobs", params=auth()).json()["jobs"][0]["id"]

    assert client.get("/api/jobs", params=auth(BOB)).json()["jobs"] == []
    assert client.get("/api/jobs/next", params=auth(BOB)).json() == {"job": None}

    # Отчитаться за чужое задание нельзя даже зная его id.
    assert code(
        client.post(f"/api/jobs/{job_id}", params=auth(BOB), json={"state": "failed"})
    ) == 50
    assert code(client.post(f"/api/jobs/{job_id + 99}", params=auth(BOB), json={"state": "failed"})) == 70

    # Состояние задания из чужой очереди не подсказывает и availability.
    availability = client.get(
        f"/api/track/{created['track_id']}/availability", params=auth(BOB)
    ).json()
    assert availability["job"] is None

    own = client.get(f"/api/track/{created['track_id']}/availability", params=auth()).json()
    assert own["job"] == "pending"


def test_likes_job_state_is_per_user(client, settings):
    """`/api/likes` показывает состояние скачивания того, кто спрашивает."""
    like(client)
    like(client, BOB)
    with connect(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO jobs(kind, payload, user_id, state) VALUES('download', ?, ?, 'pending')",
            (json.dumps({"track_id": "tr_1"}), OWNER_ID),
        )

    alice = client.get("/api/likes", params=auth()).json()["tracks"]
    bob = client.get("/api/likes", params=auth(BOB)).json()["tracks"]

    assert alice[0]["state"] == "pending"
    assert bob[0]["state"] == "queued", "чужое задание не должно выглядеть как своё"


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


# --- сеть: share_scope ---------------------------------------------------


def test_default_scope_is_users(client):
    """Узел без явного скоупа виден второму пользователю — это и есть дефолт."""
    peer = register_peer(client)
    blob = digest("track-a")
    share(client, peer, [{"hash": blob}])

    seen = client.get(f"/api/network/{blob}/peers", params=auth(BOB)).json()
    assert [row["peer_id"] for row in seen["peers"]] == [peer["peer_id"]]
    # Адрес чужого узла наружу не отдаётся даже при `users`.
    assert peer["peer_id"] in json.dumps(seen)
    assert "peer.example" not in json.dumps(seen)


def test_public_scope_is_visible(client):
    peer = register_peer(client, scope="public")
    blob = digest("public-blob")
    share(client, peer, [{"hash": blob}])

    assert client.get(f"/api/network/{blob}/peers", params=auth(BOB)).json()["peers"]


def test_private_scope_is_hidden_from_others(client):
    peer = register_peer(client, scope="private")
    blob = digest("private-blob")
    share(client, peer, [{"hash": blob}])

    assert client.get(f"/api/network/{blob}/peers", params=auth(BOB)).json()["peers"] == []
    # Владелец свой узел видит всегда.
    assert [
        row["peer_id"]
        for row in client.get(f"/api/network/{blob}/peers", params=auth()).json()["peers"]
    ] == [peer["peer_id"]]


def test_unknown_scope_is_closed(client):
    """Неизвестное значение скоупа закрывает узел, а не открывает его."""
    peer = register_peer(client, scope="liked")
    blob = digest("liked-blob")
    share(client, peer, [{"hash": blob}])

    assert client.get(f"/api/network/{blob}/peers", params=auth(BOB)).json()["peers"] == []


def test_stats_count_only_visible_peers(client):
    register_peer(client, scope="private", name="alice-private")
    register_peer(client, user=BOB, name="bob-pc")

    bob_stats = client.get("/api/network/stats", params=auth(BOB)).json()
    assert bob_stats["peers"] == 1

    alice_stats = client.get("/api/network/stats", params=auth()).json()
    assert alice_stats["peers"] == 2


def test_private_share_does_not_leak_into_availability(client):
    peer = register_peer(client, scope="private")
    blob = digest("hidden-track-file")
    share(client, peer, [{"hash": blob, "size": 1234, "suffix": "mp3", "track_id": "tr_1"}])

    availability = client.get("/api/track/tr_1/availability", params=auth(BOB)).json()
    assert availability["peers"] == 0
    assert availability.get("peer_ids", []) == []

    own = client.get("/api/track/tr_1/availability", params=auth()).json()
    assert own["peers"] == 1
    assert own["source"] == "peers"


# --- медиа: чужой blob не отдаём -----------------------------------------


def test_stream_denied_for_foreign_private_blob(client):
    peer = register_peer(client, scope="private")
    share(client, peer, [{"hash": digest("foreign-file"), "track_id": "tr_1"}])

    assert code(client.get("/rest/stream.view", params={**auth(BOB), "id": "tr_1"})) == 50
    assert code(client.get("/rest/download.view", params={**auth(BOB), "id": "tr_1"})) == 50


def test_stream_allowed_for_shared_blob(client, monkeypatch):
    """Скоуп `users` — доступ есть, запрос уходит в туннель того, кто держит файл."""
    peer = register_peer(client, scope="users", tunnel="http://127.0.0.1:8181")
    share(client, peer, [{"hash": digest("shared-file"), "track_id": "tr_1"}])

    calls: list[tuple[str, str]] = []

    class _Upstream:
        status_code = 200
        headers = {"content-type": "audio/mpeg"}

        async def aiter_raw(self):
            yield b"ID3"

        async def aclose(self) -> None:
            return None

    class _Client:
        async def aclose(self) -> None:
            return None

    async def fake_open(tunnel_url: str, url_path: str, headers: dict[str, str]):
        calls.append((tunnel_url, url_path))
        return _Client(), _Upstream()

    monkeypatch.setattr(media, "_open_upstream", fake_open)

    response = client.get("/rest/stream.view", params={**auth(BOB), "id": "tr_1"})
    assert response.status_code == 200
    assert response.content == b"ID3"
    assert calls and calls[0][1] == "/stream/tr_1"
    assert calls[0][0] == "http://127.0.0.1:8181", "медиа идёт в туннель владельца файла"


def test_foreign_peer_without_tunnel_is_not_proxied(client, monkeypatch):
    """Разрешённый чужой узел без туннеля — честный отказ, а не общий туннель.

    Раньше такой запрос уходил в `DMU_TUNNEL_URL`, то есть на ПК владельца
    сервиса: второй пользователь попадал в чужую библиотеку.
    """
    peer = register_peer(client, scope="users")
    share(client, peer, [{"hash": digest("no-tunnel-file"), "track_id": "tr_1"}])

    async def fake_open(*args, **kwargs):
        raise AssertionError("чужой узел без туннеля проксировать некуда")

    monkeypatch.setattr(media, "_open_upstream", fake_open)

    assert code(client.get("/rest/stream.view", params={**auth(BOB), "id": "tr_1"})) == 50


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


# --- чистая логика скоупов -----------------------------------------------


def test_peer_visible_rule():
    assert peer_visible("private", "u_a", "u_b") is False
    assert peer_visible("none", "u_a", "u_b") is False
    assert peer_visible("users", "u_a", "u_b") is True
    assert peer_visible("users", "u_a", "u_a") is True
    assert peer_visible("private", "u_a", "u_a") is True
    assert peer_visible(None, "u_a", "u_b") is True
    assert peer_visible("all", "u_a", "u_b") is True
    assert peer_visible("public", "u_a", "u_b") is True
    assert peer_visible("liked", "u_a", "u_b") is False
