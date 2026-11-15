"""Индекс сети: секрет узла, лимиты, снятие с раздачи, приватные адреса."""

from __future__ import annotations

import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.main import create_app

PEER_TTL = 180
ENDPOINT = "https://peer.example:9100"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture()
def client(tmp_path, secret_key):
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
        peer_ttl_seconds=PEER_TTL,
    )
    return TestClient(create_app(settings))


def auth() -> dict:
    return {"u": "tester", "p": "secret", "v": "1.15.0", "c": "test", "f": "json"}


def register(client, name="peer-one", endpoint=ENDPOINT) -> dict:
    return client.post(
        "/api/network/register", params=auth(), json={"name": name, "endpoint": endpoint}
    ).json()


def have(client, peer: dict, blobs, endpoint=None, full=True):
    return client.post(
        f"/api/network/{peer['peer_id']}/have",
        params=auth(),
        headers={"x-peer-secret": peer["peer_secret"]},
        json={"blobs": blobs, "endpoint": endpoint, "full": full},
    )


def test_register_returns_secret_once_and_stores_only_hash(client):
    peer = register(client)
    assert peer["peer_id"].startswith("pr_")
    assert len(peer["peer_secret"]) >= 32

    with connect(client.app.state.settings.db_path) as conn:
        stored = conn.execute(
            "SELECT secret_hash FROM peers WHERE id = ?", (peer["peer_id"],)
        ).fetchone()["secret_hash"]

    assert stored != peer["peer_secret"]
    assert stored == hashlib.sha256(peer["peer_secret"].encode()).hexdigest()


def test_have_requires_secret(client):
    peer = register(client)
    blob = {"hash": digest("x"), "size": 10}

    without = client.post(
        f"/api/network/{peer['peer_id']}/have", params=auth(), json={"blobs": [blob]}
    )
    assert without.json()["subsonic-response"]["error"]["code"] == 50

    wrong = client.post(
        f"/api/network/{peer['peer_id']}/have",
        params=auth(),
        headers={"x-peer-secret": "not-the-secret"},
        json={"blobs": [blob]},
    )
    assert wrong.json()["subsonic-response"]["error"]["code"] == 50


def test_have_with_secret_registers_share(client):
    peer = register(client)
    blob_hash = digest("track-a")
    response = have(client, peer, [{"hash": blob_hash, "size": 9000, "suffix": "mp3"}])
    assert response.json()["shared"] == 1

    lookup = client.get(f"/api/network/{blob_hash}/peers", params=auth()).json()
    assert len(lookup["peers"]) == 1
    assert lookup["peers"][0]["peer_id"] == peer["peer_id"]
    # Адрес чужого узла наружу не отдаём: клиенту для WebRTC хватает peer_id.
    assert "endpoint" not in lookup["peers"][0]
    assert "endpoint" not in json.dumps(lookup)


def test_endpoint_must_not_be_private(client):
    for bad in ("http://127.0.0.1:9000", "http://192.168.1.10:9000", "ftp://host:1", "http://localhost:1"):
        response = client.post(
            "/api/network/register", params=auth(), json={"name": "p", "endpoint": bad}
        )
        assert response.json()["subsonic-response"]["error"]["code"] == 10, bad


def test_full_list_removes_missing_shares(client):
    peer = register(client)
    first, second = digest("one"), digest("two")
    have(client, peer, [{"hash": first}, {"hash": second}])

    have(client, peer, [{"hash": first}], full=True)

    assert client.get(f"/api/network/{first}/peers", params=auth()).json()["peers"]
    # Файл в каталоге остаётся известным, но раздавать его больше никто не обещает.
    assert client.get(f"/api/network/{second}/peers", params=auth()).json()["peers"] == []


def test_partial_update_keeps_other_shares(client):
    peer = register(client)
    first, second = digest("one"), digest("two")
    have(client, peer, [{"hash": first}])
    have(client, peer, [{"hash": second}], full=False)

    for blob_hash in (first, second):
        assert client.get(f"/api/network/{blob_hash}/peers", params=auth()).json()["peers"]


def test_too_many_blobs_rejected(client):
    peer = register(client)
    blobs = [{"hash": digest(str(i))} for i in range(501)]
    response = have(client, peer, blobs)
    assert response.json()["subsonic-response"]["error"]["code"] == 10


def test_stale_share_disappears(client):
    peer = register(client)
    blob_hash = digest("stale")
    have(client, peer, [{"hash": blob_hash}])

    with connect(client.app.state.settings.db_path) as conn:
        conn.execute(
            "UPDATE peer_blobs SET last_seen = datetime('now', '-1 hour') WHERE hash = ?",
            (blob_hash,),
        )

    assert client.get(f"/api/network/{blob_hash}/peers", params=auth()).json()["peers"] == []


def test_stats_reports_limits(client):
    peer = register(client)
    have(client, peer, [{"hash": digest("s")}])
    stats = client.get("/api/network/stats", params=auth()).json()

    assert stats["peers"] == 1
    assert stats["blobs"] == 1
    assert stats["shares"] == 1
    assert stats["limits"]["blobs_per_call"] == 500


def test_job_done_links_blob_to_track(client):
    track = {"id": "777", "title": "Blob Song", "artist": "T", "album": "A"}
    track_id = client.post("/api/want", params=auth(), json=track).json()["track_id"]
    job = client.get("/api/jobs/next", params=auth()).json()["job"]

    blob_hash = digest("Blob Song")
    client.post(
        f"/api/jobs/{job['id']}",
        params=auth(),
        json={"state": "done", "size": 8000000, "suffix": "mp3", "sha256": blob_hash},
    )

    with connect(client.app.state.settings.db_path) as conn:
        link = conn.execute(
            "SELECT hash FROM track_blobs WHERE track_id = ?", (track_id,)
        ).fetchone()
        blob = conn.execute("SELECT size FROM blobs WHERE hash = ?", (blob_hash,)).fetchone()

    assert link["hash"] == blob_hash
    assert blob["size"] == 8000000
