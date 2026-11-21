"""P3: файл отдаёт конкретный узел, а не единственный туннель сервиса.

Смысл: у двух пользователей два ПК и два обратных туннеля. Раньше `stream`
всегда шёл в `DMU_TUNNEL_URL`, то есть второй пользователь попадал в библиотеку
первого. Теперь адрес берётся у того узла, который держит файл, а «нет держателя»
и «держит чужой закрытый узел» — разные честные ошибки.

Тесты подменяют только `media._open_upstream`: сам httpx сюда не пускаем.
"""

from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.main import create_app
from app.routes import media
from app.security import load_key
from app.users import create_user

ALICE = "alice"
ALICE_PASSWORD = "alice-pass"
BOB = "bob"
BOB_PASSWORD = "bob-pass"

# `/rest/stream` теперь умеет откат в интернет-источник: в этих тестах он
# подменён отказом, иначе каждый «нет держателя» тянул бы `yt-dlp`.
pytestmark = pytest.mark.usefixtures("no_server_source")

ALICE_TUNNEL = "http://127.0.0.1:8181"
BOB_TUNNEL = "http://127.0.0.1:8282"
LEGACY_TUNNEL = "http://127.0.0.1:8090"
ENDPOINT = "https://peer.example:9100"

TRACK = "tr_1"


def make_settings(tmp_path, secret_key) -> Settings:
    return Settings(
        db_path=tmp_path / "dmu.db",
        user=ALICE,
        password=ALICE_PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
        tunnel_url=LEGACY_TUNNEL,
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
            "INSERT INTO albums(id, artist_id, name) VALUES('al_1', 'ar_1', 'Гранатовый')"
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES('tr_1', 'al_1', 'ar_1', 'Романс', 200)"
        )
        conn.execute("INSERT INTO tracks(id, title) VALUES('tr_free', 'Без файла')")
    return TestClient(app, base_url="https://testserver")


@pytest.fixture()
def upstream(monkeypatch):
    """Подменяет туннель: запоминает, куда сервер пошёл, и отдаёт байты."""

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

    calls: list[tuple[str, str]] = []

    async def fake_open(tunnel_url: str, url_path: str, headers: dict[str, str]):
        calls.append((tunnel_url, url_path))
        return _Client(), _Upstream()

    monkeypatch.setattr(media, "_open_upstream", fake_open)
    return calls


def auth(user=ALICE) -> dict:
    password = ALICE_PASSWORD if user == ALICE else BOB_PASSWORD
    return {"u": user, "p": password, "v": "1.15.0", "c": "test", "f": "json"}


def code(response) -> int:
    return response.json()["subsonic-response"]["error"]["code"]


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def register(client, user=ALICE, name="pc", tunnel=None, port=None) -> dict:
    payload: dict = {"name": name, "endpoint": ENDPOINT}
    if tunnel is not None:
        payload["tunnel_url"] = tunnel
    if port is not None:
        payload["tunnel_port"] = port
    return client.post("/api/network/register", params=auth(user), json=payload).json()


def share(client, peer: dict, user=ALICE, blobs=None, **extra) -> object:
    if blobs is None:
        blobs = [{"hash": digest(f"{user}-{peer['peer_id']}"), "track_id": TRACK}]
    body = {"blobs": blobs, "endpoint": ENDPOINT, "full": True, **extra}
    return client.post(
        f"/api/network/{peer['peer_id']}/have",
        params=auth(user),
        headers={"x-peer-secret": peer["peer_secret"]},
        json=body,
    )


def scope_of(client, peer: dict, scope: str) -> None:
    with connect(client.app.state.settings.db_path) as conn:
        conn.execute("UPDATE peers SET share_scope = ? WHERE id = ?", (scope, peer["peer_id"]))


def age_peer(client, peer: dict, seconds: int = 3600) -> None:
    """Узел замолчал: пульса нет дольше TTL, туннель заведомо мёртв."""
    with connect(client.app.state.settings.db_path) as conn:
        conn.execute(
            f"UPDATE peers SET last_seen = datetime('now', '-{int(seconds)} seconds') WHERE id = ?",
            (peer["peer_id"],),
        )


# --- маршрутизация --------------------------------------------------------


def test_stale_peer_is_not_asked_for_the_file(client, upstream):
    """Узел не отвечал дольше TTL — в его туннель не идём.

    Раньше сервер держал такой запрос до 5 с на каждом клике: владелец видел
    «ищу трек…» из-за ПК, который выключен неделю.
    """
    peer = register(client, tunnel=ALICE_TUNNEL)
    share(client, peer, blobs=[{"hash": digest("alice-file"), "track_id": TRACK}])
    age_peer(client, peer)

    assert code(client.get("/rest/stream.view", params={**auth(ALICE), "id": TRACK})) == 70
    assert upstream == [], "мёртвый узел не должен получать запрос"


def test_stale_own_peer_does_not_fall_back_to_legacy_tunnel(client, upstream):
    """Старый узел без туннеля — тоже мёртвый: `DMU_TUNNEL_URL` не спасает."""
    peer = register(client)  # без tunnel_url и tunnel_port
    share(client, peer, blobs=[{"hash": digest("alice-file"), "track_id": TRACK}])
    age_peer(client, peer)

    assert code(client.get("/rest/stream.view", params={**auth(ALICE), "id": TRACK})) == 70
    assert upstream == []


def test_fresh_peer_is_still_used(client, upstream):
    """Свежий узел работает как раньше: TTL не отменяет обычную раздачу."""
    peer = register(client, tunnel=ALICE_TUNNEL)
    share(client, peer, blobs=[{"hash": digest("alice-file"), "track_id": TRACK}])

    assert client.get("/rest/stream.view", params={**auth(ALICE), "id": TRACK}).content == b"ID3"
    assert upstream == [(ALICE_TUNNEL, f"/stream/{TRACK}")]


def test_stream_goes_to_the_tunnel_of_the_file_owner(client, upstream):
    """Два пользователя, два порта: каждый получает свой ПК."""
    alice_peer = register(client, tunnel=ALICE_TUNNEL, name="alice-pc")
    share(client, alice_peer, blobs=[{"hash": digest("alice-file"), "track_id": TRACK}])

    bob_peer = register(client, user=BOB, tunnel=BOB_TUNNEL, name="bob-pc")
    share(
        client,
        bob_peer,
        user=BOB,
        blobs=[{"hash": digest("bob-file"), "track_id": TRACK}],
    )

    assert client.get("/rest/stream.view", params={**auth(BOB), "id": TRACK}).content == b"ID3"
    assert upstream[-1][0] == BOB_TUNNEL, "второй пользователь попал в чужую библиотеку"
    assert upstream[-1][1] == f"/stream/{TRACK}"

    assert client.get("/rest/stream.view", params={**auth(ALICE), "id": TRACK}).status_code == 200
    assert upstream[-1][0] == ALICE_TUNNEL


def test_download_uses_the_same_route(client, upstream):
    peer = register(client, user=BOB, tunnel=BOB_TUNNEL)
    share(client, peer, user=BOB, blobs=[{"hash": digest("bob-file"), "track_id": TRACK}])

    response = client.get("/rest/download.view", params={**auth(BOB), "id": TRACK})

    assert response.status_code == 200
    assert upstream == [(BOB_TUNNEL, f"/download/{TRACK}")]


def test_own_peer_wins_over_foreign_tunnel(client, upstream):
    """Свой файл — своя библиотека, даже если чужой узел тоже его держит."""
    alice_peer = register(client, tunnel=ALICE_TUNNEL)
    share(client, alice_peer, blobs=[{"hash": digest("shared"), "track_id": TRACK}])
    bob_peer = register(client, user=BOB, tunnel=BOB_TUNNEL)
    share(client, bob_peer, user=BOB, blobs=[{"hash": digest("shared"), "track_id": TRACK}])

    client.get("/rest/stream.view", params={**auth(ALICE), "id": TRACK})

    assert upstream[-1][0] == ALICE_TUNNEL


def test_foreign_tunnel_is_used_when_own_peer_has_none(client, upstream):
    """Свой узел без туннеля — это прежняя совместимость, а не чужая библиотека."""
    alice_peer = register(client, tunnel=ALICE_TUNNEL)
    share(client, alice_peer, blobs=[{"hash": digest("alice-only"), "track_id": TRACK}])
    own_without_tunnel = register(client, user=BOB, name="bob-old-worker")
    share(client, own_without_tunnel, user=BOB, blobs=[{"hash": digest("bob-old"), "track_id": TRACK}])

    client.get("/rest/stream.view", params={**auth(BOB), "id": TRACK})

    # Порядок решений: свой пир → разрешённый чужой → DMU_TUNNEL_URL. У боба
    # есть свой узел с файлом, поэтому чужой туннель не подставляется.
    assert upstream[-1][0] == LEGACY_TUNNEL


def test_user_without_own_peer_uses_foreign_tunnel(client, upstream):
    """Своего ПК нет — берём файл у того, кто его раздаёт, по его туннелю."""
    alice_peer = register(client, tunnel=ALICE_TUNNEL)
    share(client, alice_peer, blobs=[{"hash": digest("alice-only"), "track_id": TRACK}])

    client.get("/rest/stream.view", params={**auth(BOB), "id": TRACK})

    assert upstream[-1][0] == ALICE_TUNNEL


def test_own_peer_without_tunnel_falls_back_to_legacy_url(client, upstream):
    peer = register(client, user=BOB, name="old-worker")
    share(client, peer, user=BOB, blobs=[{"hash": digest("bob-file"), "track_id": TRACK}])

    client.get("/rest/stream.view", params={**auth(BOB), "id": TRACK})

    assert upstream == [(LEGACY_TUNNEL, f"/stream/{TRACK}")]


def test_foreign_peer_without_tunnel_is_an_error(client, upstream):
    peer = register(client, tunnel=None)
    share(client, peer, blobs=[{"hash": digest("alice-file"), "track_id": TRACK}])

    assert code(client.get("/rest/stream.view", params={**auth(BOB), "id": TRACK})) == 50
    assert upstream == [], "чужой узел без туннеля проксировать некуда"


def test_private_holder_is_not_visible(client, upstream):
    peer = register(client, tunnel=ALICE_TUNNEL)
    scope_of(client, peer, "private")
    share(client, peer, blobs=[{"hash": digest("hidden"), "track_id": TRACK}])

    assert code(client.get("/rest/stream.view", params={**auth(BOB), "id": TRACK})) == 50
    assert upstream == []


def test_no_holder_means_not_found(client, upstream):
    """Blob без держателя — это «файла сейчас нет ни у кого», а не «файл есть»."""
    peer = register(client, tunnel=ALICE_TUNNEL)
    share(client, peer, blobs=[{"hash": digest("alice-file"), "track_id": TRACK}])
    with connect(client.app.state.settings.db_path) as conn:
        conn.execute("DELETE FROM peer_blobs")

    assert code(client.get("/rest/stream.view", params={**auth(ALICE), "id": TRACK})) == 70
    assert code(client.get("/rest/download.view", params={**auth(ALICE), "id": TRACK})) == 70
    assert upstream == []


def test_track_without_blob_is_queued(client, upstream):
    body = client.get("/rest/stream.view", params={**auth(), "id": "tr_free"}).json()
    error = body["subsonic-response"]["error"]

    # Кода 70 достаточно: дальше клиент получил отказ серверного источника —
    # файла нет ни у ПК, ни в интернете.
    assert error["code"] == 70
    assert error["message"]
    assert upstream == []


# --- туннель в register и have -------------------------------------------


def test_register_stores_tunnel_and_port(client):
    peer = register(client, tunnel=ALICE_TUNNEL)

    with connect(client.app.state.settings.db_path) as conn:
        row = conn.execute(
            "SELECT tunnel_url, tunnel_port FROM peers WHERE id = ?", (peer["peer_id"],)
        ).fetchone()

    assert (row["tunnel_url"], row["tunnel_port"]) == (ALICE_TUNNEL, 8181)


def test_have_accepts_port_only(client, upstream):
    """Порт без URL: адрес всё равно loopback VPS, сервер его выводит сам."""
    peer = register(client)
    share(client, peer, blobs=[{"hash": digest("bob-file"), "track_id": TRACK}], tunnel_port=8282)

    client.get("/rest/stream.view", params={**auth(), "id": TRACK})

    assert upstream[-1][0] == BOB_TUNNEL


def test_have_keeps_tunnel_when_fields_absent(client):
    """Старый воркер не шлёт tunnel-поля — сохранённый адрес не должен пропасть."""
    peer = register(client, tunnel=ALICE_TUNNEL)
    share(client, peer, blobs=[{"hash": digest("a"), "track_id": TRACK}])

    with connect(client.app.state.settings.db_path) as conn:
        row = conn.execute(
            "SELECT tunnel_url, tunnel_port FROM peers WHERE id = ?", (peer["peer_id"],)
        ).fetchone()

    assert (row["tunnel_url"], row["tunnel_port"]) == (ALICE_TUNNEL, 8181)


def test_have_with_empty_url_clears_tunnel(client):
    peer = register(client, tunnel=ALICE_TUNNEL)
    share(client, peer, blobs=[], tunnel_url="")

    with connect(client.app.state.settings.db_path) as conn:
        row = conn.execute(
            "SELECT tunnel_url, tunnel_port FROM peers WHERE id = ?", (peer["peer_id"],)
        ).fetchone()

    assert (row["tunnel_url"], row["tunnel_port"]) == (None, None)


@pytest.mark.parametrize(
    "tunnel",
    [
        "http://127.0.0.1:70000",  # вне диапазона
        "http://127.0.0.1:80",  # привилегированный порт
        "http://127.0.0.1",  # без порта
        "http://192.168.1.5:9000",  # не loopback
        "https://127.0.0.1:9000",  # не http
        "http://127.0.0.1:9000/path",  # путь
        "http://user:pass@127.0.0.1:9000",  # логин в адресе
        "http://example.com:9000",  # чужой хост
    ],
)
def test_bad_tunnel_url_is_rejected(client, tunnel):
    response = client.post(
        "/api/network/register", params=auth(), json={"name": "p", "tunnel_url": tunnel}
    )
    assert response.json()["subsonic-response"]["error"]["code"] == 10, tunnel


def test_tunnel_port_range_is_validated(client):
    for port in (80, 0, 1023, 65536):
        response = client.post(
            "/api/network/register", params=auth(), json={"name": "p", "tunnel_port": port}
        )
        assert response.json()["subsonic-response"]["error"]["code"] == 10, port


def test_tunnel_url_and_port_must_agree(client):
    response = client.post(
        "/api/network/register",
        params=auth(),
        json={"name": "p", "tunnel_url": ALICE_TUNNEL, "tunnel_port": 9999},
    )
    assert response.json()["subsonic-response"]["error"]["code"] == 10


def test_have_validates_tunnel_before_writing(client):
    peer = register(client, tunnel=ALICE_TUNNEL)
    response = share(client, peer, blobs=[], tunnel_url="http://10.0.0.5:9000")

    assert response.json()["subsonic-response"]["error"]["code"] == 10
    with connect(client.app.state.settings.db_path) as conn:
        row = conn.execute(
            "SELECT tunnel_url FROM peers WHERE id = ?", (peer["peer_id"],)
        ).fetchone()
    assert row["tunnel_url"] == ALICE_TUNNEL, "кривой адрес не должен затирать рабочий"


def test_lookup_does_not_leak_tunnel(client):
    """Туннель — внутренний адрес сервера: наружу он не нужен."""
    peer = register(client, tunnel=ALICE_TUNNEL)
    blob = digest("alice-file")
    share(client, peer, blobs=[{"hash": blob, "track_id": TRACK}])

    body = client.get(f"/api/network/{blob}/peers", params=auth()).text

    assert "8181" not in body
    assert "tunnel" not in body
