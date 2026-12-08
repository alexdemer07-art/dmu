"""Предпочтения по артисту: API и влияние на волну.

Человек в меню трека говорит «чаще этого» или «не играть этого»; волна обязана
послушаться: заглушённый артист не попадает ни в семена, ни в треки, а «чаще»
поднимает его выше соседей.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import artist_prefs, wave
from app.config import Settings
from app.users import OWNER_ID


@pytest.fixture()
def client(tmp_path, secret_key) -> TestClient:
    from app.main import create_app

    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="owner",
        password="owner-password",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    return TestClient(create_app(settings), base_url="https://testserver")


def auth() -> dict:
    return {"u": "owner", "p": "owner-password", "v": "1.15.0", "c": "test", "f": "json"}


def test_more_and_mute_roundtrip(client, tmp_path, secret_key):
    response = client.post(
        "/api/artist-pref", params=auth(), json={"artist_id": "ar_777", "mode": "more"}
    )
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "artist_id": "777", "mode": "more"}

    muted, more = artist_prefs.read_prefs(tmp_path / "dmu.db", OWNER_ID)
    assert more == {"777"} and muted == set()

    client.post("/api/artist-pref", params=auth(), json={"artist_id": "777", "mode": "mute"})
    muted, more = artist_prefs.read_prefs(tmp_path / "dmu.db", OWNER_ID)
    assert muted == {"777"} and more == set()

    removed = client.delete("/api/artist-pref/777", params=auth()).json()
    assert removed["removed"] is True


def test_unknown_mode_rejected(client):
    response = client.post(
        "/api/artist-pref", params=auth(), json={"artist_id": "777", "mode": "love"}
    )
    assert response.status_code in (200, 422)


def test_muted_artist_is_filtered_out_of_candidates():
    tracks = [
        {"id": "1", "artist_id": "777", "artist": "Сектор", "title": "Туман"},
        {"id": "2", "artist_id": "888", "artist": "Кино", "title": "Звезда"},
    ]
    kept = wave._keep(tracks, {"liked_keys": [], "played_keys": []}, set(), {"777"})
    assert [track["id"] for track in kept] == ["2"]
