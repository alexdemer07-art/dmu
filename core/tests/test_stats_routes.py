"""Маршруты статистики: /api/listens с qualified, /api/stats/me и скробблы."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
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


def make_client(tmp_path, secret_key):
    settings = make_settings(tmp_path, secret_key)
    app = create_app(settings)
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_1', 'ar_1', 'Романс', 205)"
        )
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_2', 'ar_1', 'Выхода нет', 306)"
        )
    return TestClient(app, base_url="https://testserver"), settings


def login(client: TestClient, username: str = OWNER, password: str = PASSWORD):
    response = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text


def add_viewer(settings: Settings) -> str:
    with connect(settings.db_path) as conn:
        principal = create_user(
            conn,
            load_key(settings.secret_key),
            VIEWER,
            VIEWER_PASSWORD,
            role="user",
        )
    return principal.user_id


def stats_rows(settings: Settings):
    with connect(settings.db_path) as conn:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT user_id, day, track_id, plays, seconds FROM stats_daily"
            )
        ]


def test_qualified_listen_records_one_play(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)
    login(client)

    response = client.post(
        "/api/listens",
        json={
            "track_id": "tr_1",
            "seconds": 32,
            "source": "app",
            "qualified": True,
        },
        headers=CSRF,
    )
    assert response.status_code == 200
    assert response.json()["subsonic-response"]["status"] == "ok"
    rows = stats_rows(settings)
    assert len(rows) == 1
    assert rows[0]["track_id"] == "tr_1"
    assert rows[0]["plays"] == 1
    assert rows[0]["seconds"] == 205

    # Без qualified статистика не растёт.
    client.post(
        "/api/listens",
        json={"track_id": "tr_2", "seconds": 30, "source": "app"},
        headers=CSRF,
    )
    assert len(stats_rows(settings)) == 1

    body = client.get("/api/stats/me", params={"period": "month"}).json()
    assert body["status"] == "ok"
    assert body["summary"]["plays"] == 1
    assert body["top_tracks"][0]["track_id"] == "tr_1"


def test_stats_me_is_personal_and_requires_auth(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)
    add_viewer(settings)

    unauth = client.get("/api/stats/me")
    assert unauth.json()["subsonic-response"]["status"] == "failed"

    login(client)
    client.post(
        "/api/listens",
        json={"track_id": "tr_1", "seconds": 40, "qualified": True},
        headers=CSRF,
    )
    assert client.get("/api/stats/me").json()["summary"]["plays"] == 1

    login(client, VIEWER, VIEWER_PASSWORD)
    viewer = client.get("/api/stats/me").json()
    assert viewer["status"] == "ok"
    assert viewer["summary"]["plays"] == 0
    assert viewer["top_tracks"] == []


def test_stats_me_rejects_unknown_period(tmp_path, secret_key):
    client, _ = make_client(tmp_path, secret_key)
    login(client)

    response = client.get("/api/stats/me", params={"period": "day"})

    body = response.json()["subsonic-response"]
    assert body["status"] == "failed"
    assert body["error"]["code"] == 10


def _scrobble(client, submission: str, track_id: str = "tr_1", reports_time=False):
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
    response = client.get("/rest/scrobble", params=params)
    assert response.status_code == 200, response.text
    return response.json()["subsonic-response"]


def test_scrobble_third_party_counts_and_native_does_not_double(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)

    # Сторонний клиент: submission=true без reportsTime → оценка по длительности.
    assert _scrobble(client, "true", "tr_1")["status"] == "ok"
    rows = stats_rows(settings)
    assert len(rows) == 1 and rows[0]["plays"] == 1 and rows[0]["seconds"] == 205

    # Наш клиент: reportsTime=true + точный qualified-пакет → один play, не два.
    assert _scrobble(client, "true", "tr_2", reports_time=True)["status"] == "ok"
    login(client)
    client.post(
        "/api/listens",
        json={
            "track_id": "tr_2",
            "seconds": 45,
            "source": "app",
            "qualified": True,
        },
        headers=CSRF,
    )
    with connect(settings.db_path) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM stats_daily WHERE track_id = 'tr_2'"
        ).fetchone()[0]
        plays = conn.execute(
            "SELECT plays FROM stats_daily WHERE track_id = 'tr_2'"
        ).fetchone()["plays"]
    assert count == 1
    assert plays == 1
