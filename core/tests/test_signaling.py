"""Сигналинг WebRTC: доставка между узлами, секрет, лимиты и TTL."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import SCHEMA_VERSION, connect, init_db
from app.main import create_app

SESSION = "session-abc-123"
ENDPOINT = "https://peer.example:9100"


@pytest.fixture()
def client(tmp_path, secret_key):
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    return TestClient(create_app(settings))


def auth() -> dict:
    return {"u": "tester", "p": "secret", "v": "1.15.0", "c": "test", "f": "json"}


def register(client, name="peer") -> dict:
    response = client.post(
        "/api/network/register",
        params=auth(),
        json={"name": name, "endpoint": ENDPOINT},
    )
    return response.json()


def send(client, peer: dict, *, to: dict, kind="offer", payload=None, session=SESSION):
    return client.post(
        "/api/rtc/signal",
        params=auth(),
        headers={"x-peer-secret": peer["peer_secret"]},
        json={
            "session_id": session,
            "from_peer": peer["peer_id"],
            "to_peer": to["peer_id"],
            "kind": kind,
            "payload": payload or {"sdp": "v=0", "type": kind},
        },
    )


def poll(client, peer: dict) -> list[dict]:
    return client.get(
        "/api/rtc/poll",
        params={**auth(), "peer_id": peer["peer_id"]},
        headers={"x-peer-secret": peer["peer_secret"]},
    ).json()["signals"]


def test_offer_is_delivered_to_target(client):
    caller, callee = register(client, "pc"), register(client, "phone")

    response = send(client, caller, to=callee)
    assert response.json()["status"] == "ok"
    assert response.json()["signal_id"] > 0

    signals = poll(client, callee)
    assert len(signals) == 1
    assert signals[0]["kind"] == "offer"
    assert signals[0]["from_peer"] == caller["peer_id"]
    assert signals[0]["session_id"] == SESSION
    assert signals[0]["payload"]["sdp"] == "v=0"

    # Отправитель не должен видеть собственный offer в своём ящике.
    assert poll(client, caller) == []


def test_answer_and_ice_round_trip(client):
    caller, callee = register(client, "pc"), register(client, "phone")

    send(client, caller, to=callee, kind="offer")
    offer = poll(client, callee)[0]
    assert offer["kind"] == "offer"

    send(client, callee, to=caller, kind="answer", payload={"sdp": "v=0 answer"})
    send(client, callee, to=caller, kind="ice", payload={"candidate": "candidate:1 1 udp"})

    inbox = poll(client, caller)
    assert [item["kind"] for item in inbox] == ["answer", "ice"]
    assert inbox[1]["payload"]["candidate"].startswith("candidate:1")


def test_delivered_signals_are_not_repeated(client):
    caller, callee = register(client, "pc"), register(client, "phone")
    send(client, caller, to=callee)

    assert len(poll(client, callee)) == 1
    assert poll(client, callee) == []


def test_signal_requires_sender_secret(client):
    caller, callee = register(client, "pc"), register(client, "phone")

    without = client.post(
        "/api/rtc/signal",
        params=auth(),
        json={
            "session_id": SESSION,
            "from_peer": caller["peer_id"],
            "to_peer": callee["peer_id"],
            "kind": "offer",
            "payload": {"sdp": "v=0"},
        },
    )
    assert without.json()["subsonic-response"]["error"]["code"] == 50

    # Чужой секрет: нельзя отправить сигнал от имени другого узла.
    wrong = client.post(
        "/api/rtc/signal",
        params=auth(),
        headers={"x-peer-secret": "not-the-secret"},
        json={
            "session_id": SESSION,
            "from_peer": caller["peer_id"],
            "to_peer": callee["peer_id"],
            "kind": "offer",
            "payload": {"sdp": "v=0"},
        },
    )
    assert wrong.json()["subsonic-response"]["error"]["code"] == 50
    assert poll(client, callee) == []


def test_poll_requires_target_secret(client):
    caller, callee = register(client, "pc"), register(client, "phone")
    send(client, caller, to=callee)

    response = client.get(
        "/api/rtc/poll",
        params={**auth(), "peer_id": callee["peer_id"]},
        headers={"x-peer-secret": "wrong"},
    )
    assert response.json()["subsonic-response"]["error"]["code"] == 50


def test_cannot_signal_to_self(client):
    peer = register(client)
    response = send(client, peer, to=peer)
    assert response.json()["subsonic-response"]["error"]["code"] == 10


def test_unknown_target_rejected(client):
    peer = register(client)
    response = send(client, peer, to={"peer_id": "pr_0000000000000000"})
    assert response.json()["subsonic-response"]["error"]["code"] == 70


def test_oversized_payload_rejected(client):
    caller, callee = register(client, "pc"), register(client, "phone")
    huge = {"sdp": "x" * (70 * 1024)}
    response = send(client, caller, to=callee, payload=huge)
    assert response.json()["subsonic-response"]["error"]["code"] == 10


def test_pending_limit_per_peer(client):
    caller, callee = register(client, "pc"), register(client, "phone")
    for _ in range(200):
        assert send(client, caller, to=callee).json()["status"] == "ok"

    overflow = send(client, caller, to=callee)
    assert overflow.json()["subsonic-response"]["error"]["code"] == 50


def test_stale_signals_expire(client):
    caller, callee = register(client, "pc"), register(client, "phone")
    send(client, caller, to=callee)

    with connect(client.app.state.settings.db_path) as conn:
        conn.execute("UPDATE rtc_signals SET created_at = datetime('now', '-10 minutes')")

    assert poll(client, callee) == []


def test_schema_migrates_v2_database_to_current(tmp_path):
    """Боевая база была на версии 2: сигналинг и пользователи появляются без пересоздания."""
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE tracks (id TEXT PRIMARY KEY)")
    raw.execute("PRAGMA user_version = 2")
    raw.commit()
    raw.close()

    init_db(path)

    with connect(path) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'rtc_signals'"
        ).fetchone()
        users = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'users'"
        ).fetchone()

    assert version == SCHEMA_VERSION
    assert table is not None
    assert users is not None


def test_stats_reports_limits(client):
    caller, callee = register(client, "pc"), register(client, "phone")
    send(client, caller, to=callee)

    body = client.get("/api/rtc/stats", params=auth()).json()
    assert body["signals_total"] == 1
    assert body["signals_pending"] == 1
    assert body["limits"]["pending_per_peer"] == 200
