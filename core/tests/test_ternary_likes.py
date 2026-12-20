"""Тринарные лайки: like / neutral / dislike, взаимно исключающие.

Одна песня с разными Deezer-id не получает второй трек, второй лайк или второе
задание; старые id удалённых дублей (alias'ы) ведут на канон во всех точках
записи: `/api/want`, импорт, `/rest/star`, `/rest/unstar`, `/rest/dislike`,
`/rest/undislike`, `/api/unwant`.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import reactions, tracks
from app.config import Settings
from app.db import connect, init_db
from app.main import create_app
from app.users import OWNER_ID

USER = "tester"
PASSWORD = "secret-pass"

TRACK = {
    "id": "72079871",
    "title": "Три полоски",
    "artist": "Animal ДжаZ",
    "artist_id": "1",
    "album": "Альбом",
    "album_id": "10",
    "duration": 263,
}

TRACK_CLONE = {
    "id": "1578279702",
    "title": "Три полоски (Remastered)",
    "artist": "Animal ДжаZ",
    "artist_id": "1",
    "album": "Переиздание",
    "album_id": "20",
    "duration": 231,
}


def make_client(tmp_path, secret_key) -> tuple[TestClient, Settings]:
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    return TestClient(create_app(settings), base_url="https://testserver"), settings


def auth(**extra) -> dict:
    base = {"u": USER, "p": PASSWORD, "v": "1.16.1", "c": "test", "f": "json"}
    base.update(extra)
    return base


def subsonic_call(client: TestClient, method: str, track_id: str) -> dict:
    response = client.get(f"/rest/{method}", params={**auth(), "id": track_id})
    assert response.status_code == 200, response.text
    return response.json()["subsonic-response"]


@pytest.fixture()
def reactions_db(tmp_path):
    path = tmp_path / "dmu.db"
    init_db(path)
    return path


def test_reactions_are_ternary_and_mutually_exclusive(reactions_db):
    with connect(reactions_db) as conn:
        conn.execute("INSERT INTO users(id, username) VALUES('u1', 'user1')")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Band')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title) VALUES('tr_1', 'ar_1', 'Song')"
        )
        assert reactions.state(conn, "u1", "tr_1") == "neutral"

        reactions.set_like(conn, "u1", "tr_1")
        reactions.set_like(conn, "u1", "tr_1")
        assert reactions.state(conn, "u1", "tr_1") == "like"
        assert conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0] == 1

        # Дизлайк снимает лайк, а не живёт рядом.
        reactions.set_dislike(conn, "u1", "tr_1")
        assert reactions.state(conn, "u1", "tr_1") == "dislike"
        assert conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM dislikes").fetchone()[0] == 1

        # Лайк снимает дизлайк.
        reactions.set_like(conn, "u1", "tr_1")
        assert reactions.state(conn, "u1", "tr_1") == "like"
        assert conn.execute("SELECT COUNT(*) FROM dislikes").fetchone()[0] == 0

        reactions.clear_like(conn, "u1", "tr_1")
        assert reactions.state(conn, "u1", "tr_1") == "neutral"
        assert conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0] == 0

        reactions.set_dislike(conn, "u1", "tr_1")
        reactions.clear_dislike(conn, "u1", "tr_1")
        assert reactions.state(conn, "u1", "tr_1") == "neutral"


def test_want_with_clone_deezer_id_reuses_canonical_like_and_job(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)

    first = client.post("/api/want", params=auth(), json=TRACK).json()
    second = client.post("/api/want", params=auth(), json=TRACK_CLONE).json()

    assert first["track_id"] == second["track_id"] == "tr_72079871"
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0] == 1
        assert conn.execute(
            "SELECT user_id, track_id FROM likes"
        ).fetchone()[:] == (OWNER_ID, "tr_72079871")
        jobs = [row["payload"] for row in conn.execute("SELECT payload FROM jobs")]
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert json.loads(jobs[0])["track_id"] == "tr_72079871"


def test_want_does_not_queue_download_when_canonical_already_has_file(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)
    client.post("/api/want", params=auth(), json=TRACK)
    with connect(settings.db_path) as conn:
        conn.execute("UPDATE jobs SET state = 'done'")
        conn.execute(
            "UPDATE tracks SET size = 123456, suffix = 'mp3' "
            "WHERE id = 'tr_72079871'"
        )

    third = client.post(
        "/api/want", params=auth(), json={**TRACK, "id": "429694692"}
    ).json()

    assert third["track_id"] == "tr_72079871"
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_import_commit_reuses_canonical_for_clone_deezer_id(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)
    first = client.post("/api/import/commit", params=auth(), json={"tracks": [TRACK]}).json()
    second = client.post(
        "/api/import/commit", params=auth(), json={"tracks": [TRACK_CLONE]}
    ).json()

    assert first["status"] == second["status"] == "ok"
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_star_dislike_unstar_undislike_are_ternary_and_resolve_alias(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)
    with connect(settings.db_path) as conn:
        canonical = tracks.ensure_track(
            conn,
            tracks.TrackCard(
                id="72079871",
                title="Три полоски",
                artist="Animal ДжаZ",
                artist_id="1",
                duration=263,
            ),
        )
        conn.execute(
            "INSERT INTO track_aliases(alias_id, track_id) VALUES('tr_old', ?)",
            (canonical,),
        )

    def state() -> tuple[list[str], list[str]]:
        with connect(settings.db_path) as conn:
            likes = [row["track_id"] for row in conn.execute("SELECT track_id FROM likes")]
            dislikes = [
                row["track_id"] for row in conn.execute("SELECT track_id FROM dislikes")
            ]
        return likes, dislikes

    assert subsonic_call(client, "star", "tr_old")["status"] == "ok"
    assert state() == (["tr_72079871"], [])

    # Звезда поверх дизлайка и дизлайк поверх звезды: состояния исключающие.
    assert subsonic_call(client, "dislike", "tr_old")["status"] == "ok"
    assert state() == ([], ["tr_72079871"])

    assert subsonic_call(client, "star", "tr_old")["status"] == "ok"
    assert state() == (["tr_72079871"], [])

    assert subsonic_call(client, "unstar", "tr_old")["status"] == "ok"
    assert state() == ([], [])

    assert subsonic_call(client, "star", "tr_72079871")["status"] == "ok"
    assert subsonic_call(client, "unstar", "tr_72079871")["status"] == "ok"
    assert state() == ([], [])

    assert subsonic_call(client, "dislike", "tr_72079871")["status"] == "ok"
    assert subsonic_call(client, "undislike", "tr_old")["status"] == "ok"
    assert state() == ([], [])


def test_api_unwant_resolves_alias_to_canonical(tmp_path, secret_key):
    client, settings = make_client(tmp_path, secret_key)
    client.post("/api/want", params=auth(), json=TRACK)
    with connect(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO track_aliases(alias_id, track_id) "
            "VALUES('tr_old', 'tr_72079871')"
        )

    removed = client.delete("/api/want/tr_old", params=auth()).json()

    assert removed["track_id"] == "tr_72079871"
    assert removed["liked"] is False
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0] == 0
