"""Доступ к панели, управление сеансами и жизненный цикл приглашения."""

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app import listens, sessions, users
from app.config import Settings
from app.db import connect
from app.main import create_app
from app.security import load_key

CSRF = {"X-DMU-CSRF": "1"}


@pytest.fixture()
def panel(tmp_path, secret_key):
    settings = Settings(
        db_path=tmp_path / "admin.db", user="owner", password="own-pass",
        host="127.0.0.1", port=8080, secret_key=secret_key, public_url="https://testserver",
    )
    app = create_app(settings)
    client = TestClient(app, base_url=settings.public_url)
    with connect(settings.db_path) as db:
        member = users.create_user(db, load_key(secret_key), "member", "listener-pass")
    client.post("/api/auth/login", json={"username": "owner", "password": "own-pass"})
    return client, settings, member.user_id


def test_access_and_csrf(panel):
    client, settings, uid = panel
    path = f"/api/admin/users/{uid}/access"
    assert client.post(path, json={"action": "disable"}).status_code == 403
    assert client.post("/api/admin/invites", json={}).status_code == 403
    assert client.delete("/api/admin/invites/foo").status_code == 403
    for action in ("disable", "enable", "logout"):
        assert client.post(
            f"/api/admin/users/{users.OWNER_ID}/access", json={"action": action}, headers=CSRF
        ).status_code == 403
    assert client.post(path, json={"action": "remove"}, headers=CSRF).status_code == 422
    client.post("/api/auth/login", json={"username": "member", "password": "listener-pass"})
    assert client.get("/api/admin/invites").status_code == 403
    assert client.post("/api/admin/invites", json={}, headers=CSRF).status_code == 403
    assert client.delete("/api/admin/invites/foo", headers=CSRF).status_code == 403
    assert client.post(path, json={"action": "disable"}, headers=CSRF).status_code == 403
    with connect(settings.db_path) as db:
        assert not db.execute("SELECT COUNT(*) FROM invites").fetchone()[0]
        assert users.user_by_username(db, "member")["disabled_at"] is None


def test_sessions_and_access_restoration(panel):
    client, settings, uid = panel
    path = f"/api/admin/users/{uid}/access"
    def change(action):
        return client.post(path, json={"action": action}, headers=CSRF).json()

    with connect(settings.db_path) as db:
        sessions.create_session(db, uid)
        sessions.create_session(db, uid, kind="device")
        sessions.create_session(db, uid, ttl_seconds=-1)
    response = client.get("/api/admin/stats")
    assert "no-store" in response.headers["cache-control"]
    member = next(u for u in response.json()["users"] if u["id"] == uid)
    assert member["sessions"] == 2 and member["online"]
    assert change("logout")["closed"] == 3
    guest = TestClient(client.app, base_url=settings.public_url)
    def login():
        return guest.post("/api/auth/login", json={
            "username": "member", "password": "listener-pass",
        }).json()["subsonic-response"]["status"]
    assert login() == "ok"
    assert change("disable")["closed"] == 1
    assert login() == "failed"
    assert client.get("/api/admin/stats").json()["now"]["people"] == 1
    change("enable")
    assert "id" not in guest.get("/api/me").json()
    assert login() == "ok"
    assert guest.get("/api/me").json()["id"] == uid


@pytest.mark.parametrize("body", [
    {"ttl_hours": 0}, {"ttl_hours": 721}, {"max_uses": 0},
    {"max_uses": 1001}, {"role": "owner"}, {"max_uses": True},
])
def test_invite_constraints(panel, body):
    client, _, _ = panel
    assert client.post("/api/admin/invites", json=body, headers=CSRF).status_code == 422


def test_invite_lifecycle(panel):
    client, settings, _ = panel
    issued = client.post("/api/admin/invites", json={"max_uses": 2}, headers=CSRF)
    assert issued.status_code == 201 and "no-store" in issued.headers["cache-control"]
    data = issued.json()
    assert data["url"].startswith(settings.public_url + "/invite/")
    code = data["url"].split("/")[-1]
    guest = TestClient(client.app, base_url=settings.public_url)
    def register(name):
        return guest.post("/api/auth/register", json={
            "username": name, "password": "test-invite", "code": code,
        }).json()["subsonic-response"]["status"]
    assert register("viewer") == "ok"
    listing = client.get("/api/admin/invites")
    assert code not in listing.text and "code_hash" not in listing.text
    invite, = listing.json()["invites"]
    assert invite["active"] and invite["uses"] == 1 and invite["role"] == "user"
    assert client.delete("/api/admin/invites/" + data["id"], headers=CSRF).json()["revoked"]
    assert register("another") == "failed"
    assert not client.get("/api/admin/invites").json()["invites"][0]["active"]


def test_calendar_window_matches_chart(panel):
    _, settings, uid = panel
    now = dt.datetime(2027, 1, 1, 22, 0)
    with connect(settings.db_path) as db:
        for delta in [0, 1, 6, 7, 29, 30]:
            listens.record(db, uid, seconds=60, now=now - dt.timedelta(days=delta))
        summary = listens.summary(db, now=now)
    assert summary["days"][-1]["date"] == "2027-01-02"
    assert summary["totals"]["seconds_today"] == 60
    assert summary["totals"]["seconds_7"] == 180
    assert sum(day["seconds"] for day in summary["days"]) == summary["totals"]["seconds_30"] == 300
