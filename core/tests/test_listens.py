"""Журнал прослушиваний и дашборд владельца.

Проверяем три обещания: замер пишется только от себя и только осмысленный,
сводку видит исключительно владелец, телефон попадает в журнал через scrobble.
Ретеншен — в `test_listens_retention.py` (там подменяемое время, уровень 2).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import listens
from app.config import Settings
from app.db import SCHEMA_VERSION, connect
from app.main import create_app
from app.security import load_key
from app.users import create_user

OWNER = "tester"
PASSWORD = "secret-pass"
VIEWER = "viewer"
VIEWER_PASSWORD = "viewer-pass"

CSRF = {"X-DMU-CSRF": "1"}


def make_settings(tmp_path, secret_key) -> Settings:
    return Settings(
        db_path=tmp_path / "dmu.db",
        user=OWNER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )


def seed_track(db_path: Path, duration: int | None = 205) -> None:
    with connect(db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) VALUES('tr_1', 'ar_1', 'Романс', ?)",
            (duration,),
        )
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_2', 'ar_1', 'Выхода нет', 306)"
        )


def make_client(tmp_path, secret_key) -> tuple[TestClient, Settings]:
    settings = make_settings(tmp_path, secret_key)
    app = create_app(settings)
    seed_track(settings.db_path)
    return TestClient(app, base_url="https://testserver"), settings


def add_viewer(settings: Settings) -> str:
    """Второй человек с ролью `user`: ему сводка видеть нельзя."""
    with connect(settings.db_path) as conn:
        principal = create_user(
            conn,
            load_key(settings.secret_key),
            VIEWER,
            VIEWER_PASSWORD,
            role="user",
        )
    return principal.user_id


def login(client: TestClient, username: str = OWNER, password: str = PASSWORD) -> None:
    response = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    assert response.json()["subsonic-response"]["status"] == "ok"


def listen_rows(settings: Settings) -> list[dict]:
    with connect(settings.db_path) as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM listens ORDER BY id")]


def test_schema_creates_listens(tmp_path, secret_key):
    """Свежая база сразу с журналом: иначе первый замер упадёт в рантайме."""
    settings = make_settings(tmp_path, secret_key)
    create_app(settings)

    with connect(settings.db_path) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(listens)").fetchall()
        }
        indexes = {
            row[1]
            for row in conn.execute("PRAGMA index_list(listens)").fetchall()
        }

    assert version == SCHEMA_VERSION
    assert {"user_id", "track_id", "played_at", "seconds", "completed", "source", "device"} <= columns
    assert {"idx_listens_user_time", "idx_listens_time"} <= indexes


@pytest.mark.parametrize(
    ("user_agent", "expected"),
    [
        ("Mozilla/5.0 (Linux; Android 15; Pixel) Chrome/158", "Android"),
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) Safari/605.1", "iOS"),
        ("Mozilla/5.0 (iPad; CPU OS 18_0) Safari/605.1", "iOS"),
        ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/157", "Windows"),
        ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) Safari/605.1", "Mac"),
        ("Mozilla/5.0 (X11; Ubuntu; Linux x86_64) Firefox/131", "Linux"),
        (None, listens.UNKNOWN_DEVICE),
        ("", listens.UNKNOWN_DEVICE),
        ("curl/8.5.0", "другое"),
    ],
)
def test_device_label(user_agent, expected):
    assert listens.device_label(user_agent) == expected


def test_record_rejects_garbage(tmp_path, secret_key):
    """Мусор от клиента не должен портить счётчики: строка не пишется вовсе."""
    settings = make_settings(tmp_path, secret_key)
    create_app(settings)

    with connect(settings.db_path) as conn:
        user_id = conn.execute("SELECT id FROM users").fetchone()["id"]
        assert listens.record(conn, user_id, seconds=0) is False
        assert listens.record(conn, user_id, seconds=-5) is False
        assert listens.record(conn, user_id, seconds="abc") is False
        assert listens.record(conn, user_id, seconds=10**6) is False
        assert listens.record(conn, user_id, seconds=10, source="ftp") is False
        assert listens.record(conn, user_id, seconds=10, source="web") is True

    rows = listen_rows(settings)
    assert len(rows) == 1
    assert rows[0]["seconds"] == 10
    assert rows[0]["source"] == "web"


def test_post_listen_records_authenticated_user(tmp_path, secret_key):
    """Замер пишется на того, кто вошёл, а id пользователя из тела не принимается."""
    client, settings = make_client(tmp_path, secret_key)
    login(client)

    response = client.post(
        "/api/listens",
        json={"track_id": "tr_1", "seconds": 42, "source": "web"},
        headers={**CSRF, "User-Agent": "Mozilla/5.0 (Linux; Android 15; Pixel)"},
    )

    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"
    rows = listen_rows(settings)
    assert len(rows) == 1
    assert rows[0]["track_id"] == "tr_1"
    assert rows[0]["seconds"] == 42
    assert rows[0]["source"] == "web"
    assert rows[0]["device"] == "Android"


@pytest.mark.parametrize(
    "payload",
    [
        {"seconds": 0},
        {"seconds": -5},
        {"seconds": "abc"},
        {"seconds": 10, "source": "ftp"},
    ],
)
def test_post_listen_rejects_garbage(tmp_path, secret_key, payload):
    client, settings = make_client(tmp_path, secret_key)
    login(client)

    response = client.post("/api/listens", json=payload, headers=CSRF)

    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 10
    assert listen_rows(settings) == []


def test_post_listen_needs_session(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)

    response = client.post("/api/listens", json={"seconds": 30}, headers=CSRF)

    # Без cookie сервер не знает даже, кто пришёл: 10 «нет параметра u».
    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] in (10, 40)
    assert listen_rows(settings) == []


def test_admin_stats_only_owner(tmp_path, secret_key):
    """Второй человек получает 403: «нет прав» не должно выглядеть как «нет данных»."""
    client, settings = make_client(tmp_path, secret_key)
    add_viewer(settings)
    login(client, VIEWER, VIEWER_PASSWORD)

    response = client.get("/api/admin/stats")

    assert response.status_code == 403
    assert "владелец" in response.json()["detail"]


def test_admin_stats_needs_session(tmp_path, secret_key):
    client, _ = make_client(tmp_path, secret_key)

    response = client.get("/api/admin/stats")

    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] in (10, 40)


def test_admin_stats_counts_owner_time(tmp_path, secret_key):
    """Сводка считает то же, что записано: минуты, дни, топы, источники."""
    client, settings = make_client(tmp_path, secret_key)
    login(client)
    user_id = None
    with connect(settings.db_path) as conn:
        user_id = conn.execute("SELECT id FROM users").fetchone()["id"]
        listens.record(conn, user_id, seconds=120, track_id="tr_1", device="Android")
        listens.record(conn, user_id, seconds=60, track_id="tr_1", device="Android")
        listens.record(
            conn, user_id, seconds=300, track_id="tr_1", source="phone", device="iOS"
        )

    body = client.get("/api/admin/stats").json()

    assert body["totals"]["seconds_30"] == 480
    assert body["totals"]["listens_30"] == 3
    assert body["totals"]["seconds_7"] == 480
    assert body["totals"]["seconds_today"] == 480
    assert len(body["days"]) == 30
    assert len(body["hours"]) == 24
    assert body["days"][-1]["seconds"] == 480
    assert body["sources"]["web"]["seconds"] == 180
    assert body["sources"]["phone"]["seconds"] == 300
    assert {row["device"] for row in body["devices"]} == {"Android", "iOS"}

    person = body["users"][0]
    assert person["username"] == OWNER
    assert person["minutes_30"] == 8.0
    assert person["minutes_7"] == 8.0
    assert person["listens_30"] == 3
    assert person["online"] is True

    assert body["top_artists"][0]["artist"] == "Сплин"
    assert body["top_artists"][0]["minutes"] == 8.0
    assert body["top_tracks"][0]["title"] == "Романс"


def test_admin_stats_lists_users_without_listens(tmp_path, secret_key):
    """Человек без единого прослушивания виден в таблице с нулями, а не исчезает."""
    client, settings = make_client(tmp_path, secret_key)
    add_viewer(settings)
    login(client)

    body = client.get("/api/admin/stats").json()

    names = {row["username"]: row for row in body["users"]}
    assert set(names) == {OWNER, VIEWER}
    assert names[VIEWER]["minutes_30"] == 0
    assert names[VIEWER]["listens_30"] == 0
    assert names[VIEWER]["likes"] == 0


def _scrobble(
    client: TestClient,
    submission: str,
    track_id: str = "tr_1",
    reports_time: bool = False,
    user_agent: str = "Mozilla/5.0 (Linux; Android 15; Pixel)",
) -> dict:
    params = {
        "u": OWNER,
        "p": PASSWORD,
        "v": "1.16.1",
        "c": "test",
        "f": "json",
        "id": track_id,
        "submission": submission,
    }
    if reports_time:
        params["reportsTime"] = "true"
    response = client.get(
        "/rest/scrobble",
        params=params,
        headers={"User-Agent": user_agent},
    )
    assert response.status_code == 200, response.text
    return response.json()["subsonic-response"]


def test_scrobble_from_native_client_does_not_double_record_time(tmp_path, secret_key):
    """Приложение шлёт точные секунды в /api/listens — оценка по скроблу лишняя."""
    client, settings = make_client(tmp_path, secret_key)
    login(client)

    assert _scrobble(
        client, "true", reports_time=True, user_agent="DMU/0.1.40 (Android)"
    )["status"] == "ok"
    response = client.post(
        "/api/listens",
        json={"track_id": "tr_1", "seconds": 137, "completed": True, "source": "app"},
        headers={**CSRF, "User-Agent": "DMU/0.1.40 (Android)"},
    )

    assert response.status_code == 200
    rows = listen_rows(settings)
    assert len(rows) == 1, "одна точная запись, а не точная + оценка"
    assert rows[0]["seconds"] == 137
    assert rows[0]["completed"] == 1
    assert rows[0]["source"] == "app"
    assert rows[0]["device"] == "Android"


def test_scrobble_from_phone_records_full_track(tmp_path, secret_key):
    """Телефон длительности не передаёт, поэтому законченный трек — целиком."""
    client, settings = make_client(tmp_path, secret_key)

    assert _scrobble(client, "true")["status"] == "ok"

    rows = listen_rows(settings)
    assert len(rows) == 1
    assert rows[0]["seconds"] == 205
    assert rows[0]["completed"] == 1
    assert rows[0]["source"] == "phone"
    assert rows[0]["device"] == "Android"


def test_scrobble_start_does_not_record_time(tmp_path, secret_key):
    """`submission=false` — «начал играть»: факта достаточно в `plays`, время неизвестно."""
    client, settings = make_client(tmp_path, secret_key)

    assert _scrobble(client, "false")["status"] == "ok"

    assert listen_rows(settings) == []
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0] == 1


def test_scrobble_without_duration_records_nothing(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)
    with connect(settings.db_path) as conn:
        conn.execute("UPDATE tracks SET duration = NULL WHERE id = 'tr_1'")

    assert _scrobble(client, "true")["status"] == "ok"

    assert listen_rows(settings) == []


def test_phone_next_track_closes_previous(tmp_path, secret_key):
    """Tempus шлёт только `submission=false`: трек закрывается следующим стартом.

    Время — реальный разрыв между скроблами, а не длительность трека: по нему
    волна отличает скип на пятой секунде от дослушанного трека.
    """
    client, settings = make_client(tmp_path, secret_key)

    _scrobble(client, "false", "tr_1")
    with connect(settings.db_path) as conn:
        conn.execute("UPDATE plays SET played_at = datetime('now', '-120 seconds')")

    _scrobble(client, "false", "tr_2")

    rows = listen_rows(settings)
    assert len(rows) == 1
    assert rows[0]["track_id"] == "tr_1"
    assert 118 <= rows[0]["seconds"] <= 122, rows[0]["seconds"]
    assert rows[0]["completed"] == 0, "120 из 205 секунд — это не дослушал"
    assert rows[0]["source"] == "phone"

    with connect(settings.db_path) as conn:
        closed_play = conn.execute(
            "SELECT played_at FROM plays WHERE track_id = 'tr_1' ORDER BY id LIMIT 1"
        ).fetchone()["played_at"]
    assert rows[0]["played_at"] == closed_play, "время берём из скробла, а не из «сейчас»"


def test_phone_duplicate_start_counts_once(tmp_path, secret_key):
    """Двойной пинг на старте того же трека не должен дать два прослушивания."""
    client, settings = make_client(tmp_path, secret_key)

    _scrobble(client, "false", "tr_1")
    _scrobble(client, "false", "tr_1")  # дубль на старте того же трека
    with connect(settings.db_path) as conn:
        conn.execute("UPDATE plays SET played_at = datetime('now', '-60 seconds')")
    _scrobble(client, "false", "tr_2")

    rows = listen_rows(settings)
    assert [row["track_id"] for row in rows] == ["tr_1"], "одна строка, не две"
    assert rows[0]["seconds"] == pytest.approx(60, abs=3)


def test_phone_completed_scrobble_is_not_double_counted(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)

    _scrobble(client, "true", "tr_1")
    _scrobble(client, "false", "tr_2")

    rows = listen_rows(settings)
    assert len(rows) == 1
    assert rows[0]["completed"] == 1
    assert rows[0]["track_id"] == "tr_1"


def test_phone_stale_scrobble_is_not_closed(tmp_path, secret_key):
    """Скробл из прошлой недели не должен оживать полным прослушиванием."""
    client, settings = make_client(tmp_path, secret_key)

    _scrobble(client, "false", "tr_1")
    with connect(settings.db_path) as conn:
        conn.execute("UPDATE plays SET played_at = datetime('now', '-7 hours')")

    _scrobble(client, "false", "tr_2")

    assert listen_rows(settings) == []


def test_phone_repeat_after_duration_is_counted(tmp_path, secret_key):
    """Тот же трек второй раз зачитываем, но не двойной пинг на старте."""
    client, settings = make_client(tmp_path, secret_key)

    _scrobble(client, "false", "tr_1")
    with connect(settings.db_path) as conn:
        conn.execute("UPDATE plays SET played_at = datetime('now', '-300 seconds')")

    _scrobble(client, "false", "tr_1")

    rows = listen_rows(settings)
    assert len(rows) == 1
    assert rows[0]["track_id"] == "tr_1"


def test_listen_packet_is_clamped(tmp_path, secret_key):
    """Час — потолок одного замера: больше не присылает даже спящая вкладка."""
    client, settings = make_client(tmp_path, secret_key)
    login(client)

    too_much = client.post("/api/listens", json={"seconds": 7200}, headers=CSRF)
    body = too_much.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 10
    assert listen_rows(settings) == []

    maximum = client.post("/api/listens", json={"seconds": 3600}, headers=CSRF)
    assert maximum.json()["subsonic-response"]["status"] == "ok"
    assert listen_rows(settings)[0]["seconds"] == 3600


def test_listen_endpoint_is_rate_limited(tmp_path, secret_key):
    """Сотня пакетов в минуту — уже аномалия: накручивать график не дадим."""
    client, settings = make_client(tmp_path, secret_key)
    login(client)

    for _ in range(120):
        response = client.post("/api/listens", json={"seconds": 5}, headers=CSRF)
        assert response.json()["subsonic-response"]["status"] == "ok"

    blocked = client.post("/api/listens", json={"seconds": 5}, headers=CSRF)
    body = blocked.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 50
    assert len(listen_rows(settings)) == 120
