"""Очередь заданий: аренда, ретраи, стрим через туннель, обложки."""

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
from app.users import create_user

# `/rest/stream` умеет откат в интернет-источник: здесь он подменён отказом,
# иначе тесты очереди ходили бы в сеть за настоящим треком.
pytestmark = pytest.mark.usefixtures("no_server_source")

TRACK = {
    "id": "555",
    "title": "Test Song",
    "artist": "Tester",
    "artist_id": "77",
    "album": "Test Album",
    "album_id": "88",
    "duration": 200,
    "cover": "https://cdn.example/cover.jpg",
}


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


def _want(client) -> str:
    return client.post("/api/want", params=auth(), json=TRACK).json()["track_id"]


def _finish(client, job_id: int, **fields) -> dict:
    body = {"state": "done", **fields}
    return client.post(f"/api/jobs/{job_id}", params=auth(), json=body).json()


def _share_with_pc(client, track_id: str) -> dict:
    """ПК-воркер заявляет файл: без держателя трек не отдаётся (см. media.py)."""
    peer = client.post(
        "/api/network/register", params=auth(), json={"name": "pc"}
    ).json()
    with connect(client.app.state.settings.db_path) as conn:
        blob = conn.execute(
            "SELECT hash FROM track_blobs WHERE track_id = ?", (track_id,)
        ).fetchone()["hash"]
    response = client.post(
        f"/api/network/{peer['peer_id']}/have",
        params=auth(),
        headers={"x-peer-secret": peer["peer_secret"]},
        json={"blobs": [{"hash": blob, "track_id": track_id}], "full": True},
    )
    assert response.json()["shared"] == 1
    return peer


def _downloaded(client) -> str:
    """Трек, у которого есть и файл (blob), и держатель, и задание в done."""
    track_id = _want(client)
    job = client.get("/api/jobs/next", params=auth()).json()["job"]
    _finish(client, job["id"], sha256=hashlib.sha256(track_id.encode()).hexdigest(), suffix="mp3")
    _share_with_pc(client, track_id)
    return track_id


def test_worker_claims_job_once(client):
    _want(client)
    first = client.get("/api/jobs/next", params=auth()).json()["job"]
    assert first is not None
    assert first["payload"]["title"] == "Test Song"
    assert first["attempts"] == 1

    assert client.get("/api/jobs/next", params=auth()).json()["job"] is None


def test_expired_lease_returns_job_to_queue(client):
    """Воркер умер после claim — задание не должно висеть вечно."""
    _want(client)
    first = client.get("/api/jobs/next", params=auth()).json()["job"]

    with connect(client.app.state.settings.db_path) as conn:
        conn.execute(
            "UPDATE jobs SET lease_until = datetime('now', '-1 minute') WHERE id = ?",
            (first["id"],),
        )

    second = client.get("/api/jobs/next", params=auth()).json()["job"]
    assert second is not None
    assert second["id"] == first["id"]
    assert second["attempts"] == 2


def test_failure_is_retried_then_given_up(client):
    track_id = _want(client)

    for attempt in range(1, 4):
        job = client.get("/api/jobs/next", params=auth()).json()["job"]
        assert job is not None
        result = client.post(
            f"/api/jobs/{job['id']}",
            params=auth(),
            json={"state": "failed", "error": "источник не нашёл"},
        ).json()

        if attempt < 3:
            assert result["will_retry"] is True
            assert result["state"] == "pending"
        else:
            assert result["will_retry"] is False
            assert result["state"] == "failed"

    assert client.get("/api/jobs/next", params=auth()).json()["job"] is None

    song = client.get("/rest/getSong.view", params={**auth(), "id": track_id}).json()
    # Путь с ПК в ответе не появляется никогда (decisions.md:29).
    assert "path" not in song["subsonic-response"]["song"]


def test_stream_unknown_track(client):
    body = client.get("/rest/stream.view", params={**auth(), "id": "tr_nope"}).json()
    assert body["subsonic-response"]["error"]["code"] == 70


def test_finish_job_does_not_store_pc_path(client):
    """Путь вида C:\\Music\\... на сервере не нужен и светит чужую файловую систему."""
    track_id = _want(client)
    job = client.get("/api/jobs/next", params=auth()).json()["job"]

    _finish(
        client,
        job["id"],
        path="C:/Users/Demer/Music/01 - Test Song.mp3",
        suffix="mp3",
        size=1234,
    )

    with connect(client.app.state.settings.db_path) as conn:
        row = conn.execute(
            "SELECT path, size, suffix FROM tracks WHERE id = ?", (track_id,)
        ).fetchone()

    assert row["path"] is None
    assert (row["size"], row["suffix"]) == (1234, "mp3")


def test_finish_job_saves_youtube_source_meta_and_track_genres(client):
    track_id = _want(client)
    job = client.get("/api/jobs/next", params=auth()).json()["job"]
    body = _finish(
        client,
        job["id"],
        provider="yt-dlp",
        ref="https://youtube.example/watch?v=vid",
        source_meta={
            "id": "vid",
            "title": "Test Song",
            "tags": ["phonk", "official video"],
            "categories": ["Music"],
            "uploader": "U" * 400,
            "secret": "must not be stored",
            "nested": {"drop": True},
        },
    )
    assert body["status"] == "ok"

    with connect(client.app.state.settings.db_path) as conn:
        raw = conn.execute(
            "SELECT provider, ref, payload FROM track_sources WHERE track_id = ?",
            (track_id,),
        ).fetchone()
        genres_rows = conn.execute(
            "SELECT kind, name, source, weight, is_primary FROM track_genres "
            "WHERE track_id = ? ORDER BY kind, name",
            (track_id,),
        ).fetchall()

    assert raw["provider"] == "youtube"
    assert raw["ref"] == "vid"
    stored = json.loads(raw["payload"])
    assert stored["tags"] == ["phonk", "official video"]
    assert "secret" not in stored and "nested" not in stored
    assert len(stored["uploader"]) <= 300
    assert [(row["kind"], row["name"], row["source"], row["weight"], row["is_primary"]) for row in genres_rows] == [
        ("leaf", "Phonk", "youtube", 0.4, 1),
        ("umbrella", "Hip-Hop & R&B", "youtube", 0.4, 1),
    ]


def test_finish_job_ignores_malformed_source_meta(client):
    track_id = _want(client)
    job = client.get("/api/jobs/next", params=auth()).json()["job"]
    body = _finish(
        client,
        job["id"],
        provider="yt-dlp",
        source_meta=["not", "an", "object"],
    )
    assert body["status"] == "ok"

    with connect(client.app.state.settings.db_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM track_sources WHERE track_id = ?", (track_id,)
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT state FROM jobs WHERE id = ?", (job["id"],)
        ).fetchone()["state"] == "done"


def test_finish_job_caps_oversized_source_meta_and_ignores_hitmo_meta(client):
    track_id = _want(client)
    job = client.get("/api/jobs/next", params=auth()).json()["job"]
    _finish(
        client,
        job["id"],
        provider="yt-dlp",
        source_meta={"id": "vid", "tags": [f"tag-{i}-" + "x" * 500 for i in range(100)]},
    )
    with connect(client.app.state.settings.db_path) as conn:
        raw = conn.execute(
            "SELECT payload FROM track_sources WHERE track_id = ?", (track_id,)
        ).fetchone()
    stored = json.loads(raw["payload"])
    assert len(stored["tags"]) == 50
    assert all(len(tag) <= 300 for tag in stored["tags"])

    other_track = client.post(
        "/api/want", params=auth(), json={**TRACK, "id": "556", "title": "Other Song"}
    ).json()["track_id"]
    job = client.get("/api/jobs/next", params=auth()).json()["job"]
    _finish(
        client,
        job["id"],
        provider="hitmo",
        source_meta={"id": "h1", "tags": ["phonk"]},
    )
    with connect(client.app.state.settings.db_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM track_sources WHERE track_id = ?", (other_track,)
        ).fetchone()[0] == 0


def test_stream_queued_track_says_queued(client):
    track_id = _want(client)
    body = client.get("/rest/stream.view", params={**auth(), "id": track_id}).json()
    error = body["subsonic-response"]["error"]
    assert error["code"] == 70
    assert error["message"]


def test_stream_without_holder_is_not_available(client, monkeypatch):
    """Blob без держателя — это не «файл есть», а «файла сейчас нет ни у кого»."""
    track_id = _want(client)
    job = client.get("/api/jobs/next", params=auth()).json()["job"]
    _finish(client, job["id"], sha256=hashlib.sha256(b"orphan-blob").hexdigest())

    async def fake_open(*args, **kwargs):
        raise AssertionError("идти некуда: держателя файла нет")

    monkeypatch.setattr(media, "_open_upstream", fake_open)

    body = client.get("/rest/stream.view", params={**auth(), "id": track_id}).json()
    error = body["subsonic-response"]["error"]
    assert error["code"] == 70
    assert error["message"]


def test_stream_proxies_from_pc(client, monkeypatch):
    track_id = _downloaded(client)
    seen = {}

    class FakeUpstream:
        status_code = 206
        headers = {
            "content-type": "audio/mpeg",
            "content-length": "8",
            "content-range": "bytes 0-7/8",
            "accept-ranges": "bytes",
        }

        async def aiter_raw(self):
            yield b"RIFF"
            yield b"data"

        async def aclose(self):
            pass

    class FakeClient:
        async def aclose(self):
            pass

    async def fake_open(tunnel_url, url_path, headers):
        seen["url"] = url_path
        seen["headers"] = headers
        seen["tunnel"] = tunnel_url
        return FakeClient(), FakeUpstream()

    monkeypatch.setattr(media, "_open_upstream", fake_open)

    response = client.get(
        "/rest/stream.view",
        params={**auth(), "id": track_id},
        headers={"range": "bytes=0-7"},
    )

    assert response.status_code == 206
    assert response.content == b"RIFFdata"
    assert seen["url"] == f"/stream/{track_id}"
    assert seen["headers"] == {"range": "bytes=0-7"}
    # Свой ПК без туннеля — это прежний единственный адрес сервиса.
    assert seen["tunnel"] == client.app.state.settings.tunnel_url


def test_stream_reports_offline_pc(client, monkeypatch):
    from app.subsonic import SubsonicError

    track_id = _downloaded(client)

    async def fake_open(*args, **kwargs):
        raise SubsonicError(0, "PC is offline or tunnel is down: connection refused")

    monkeypatch.setattr(media, "_open_upstream", fake_open)

    body = client.get("/rest/stream.view", params={**auth(), "id": track_id}).json()
    error = body["subsonic-response"]["error"]
    # ПК офлайн — это повод идти в источник, а не ответ клиенту. Источник в
    # тестах тоже недоступен, поэтому честный итог — 70.
    assert error["code"] == 70
    assert error["message"]


def test_cover_art_is_cached_on_server(client, monkeypatch):
    """Обложка отдаётся сервером: трек качать не нужно, второй раз — уже с диска."""
    from app import covers

    calls = []

    async def fake_fetch(url: str) -> bytes:
        calls.append(url)
        return b"\xff\xd8JPEGDATA"

    monkeypatch.setattr(covers, "fetch", fake_fetch)
    _want(client)

    first = client.get("/rest/getCoverArt.view", params={**auth(), "id": "al_88"})
    assert first.status_code == 200
    assert first.headers["content-type"] == "image/jpeg"
    assert first.content == b"\xff\xd8JPEGDATA"

    second = client.get("/rest/getCoverArt.view", params={**auth(), "id": "al_88"})
    assert second.content == first.content
    assert calls == [TRACK["cover"]], "второй запрос не должен ходить в каталог"


def test_cover_art_falls_back_to_redirect(client, monkeypatch):
    from app import covers

    async def failing_fetch(url: str) -> bytes:
        raise covers.CoverError("нет сети")

    monkeypatch.setattr(covers, "fetch", failing_fetch)
    _want(client)

    response = client.get(
        "/rest/getCoverArt.view", params={**auth(), "id": "al_88"}, follow_redirects=False
    )
    assert response.status_code == 302
    assert response.headers["location"] == TRACK["cover"]


def test_cover_art_unknown_item(client):
    """Обложки отвечают 404, а не 200 с конвертом: иначе загрузчик картинок
    кэширует «ошибку» как картинку, и плитка остаётся пустой навсегда."""
    body = client.get(
        "/rest/getCoverArt.view", params={**auth(), "id": "al_nope"}, follow_redirects=False
    )
    assert body.status_code == 404


def test_availability_of_queued_track(client):
    track_id = _want(client)
    body = client.get(f"/api/track/{track_id}/availability", params=auth()).json()

    assert body["available"] is False
    assert body["source"] == "internet"
    assert body["job"] == "pending"


def test_availability_of_library_track(client):
    track_id = _downloaded(client)
    body = client.get(f"/api/track/{track_id}/availability", params=auth()).json()

    assert body["available"] is True
    assert body["source"] == "library"
    assert body["peers"] == 0
    assert body["suffix"] == "mp3"


def test_availability_prefers_peers_when_someone_shares(client):
    track_id = _downloaded(client)
    blob_hash = hashlib.sha256(track_id.encode()).hexdigest()

    peer = client.post(
        "/api/network/register",
        params=auth(),
        json={"name": "friend-pc", "endpoint": "https://friend.example:9100"},
    ).json()
    client.post(
        f"/api/network/{peer['peer_id']}/have",
        params=auth(),
        headers={"x-peer-secret": peer["peer_secret"]},
        json={"blobs": [{"hash": blob_hash, "size": 1}], "endpoint": "https://friend.example:9100"},
    )

    body = client.get(f"/api/track/{track_id}/availability", params=auth()).json()
    assert body["source"] == "peers"
    assert body["peers"] == 1
    assert body["peer_ids"] == [peer["peer_id"]]


def test_availability_unknown_track(client):
    body = client.get("/api/track/tr_nope/availability", params=auth()).json()
    assert body["subsonic-response"]["error"]["code"] == 70


# --- очередь принадлежит пользователю -------------------------------------
#
# Очередь личная: у каждого свой ПК. Общая дедупликация означала бы, что лайк
# второго человека не создаёт задания — «кто-то уже качает», но качает он у себя.

BOB = {"u": "bob", "p": "bob-pass", "v": "1.15.0", "c": "test", "f": "json"}


def add_bob(client, secret_key):
    with connect(client.app.state.settings.db_path) as conn:
        return create_user(conn, load_key(secret_key), "bob", "bob-pass")


def test_second_user_liking_same_track_gets_own_job(client, secret_key):
    bob = add_bob(client, secret_key)

    mine = client.post("/api/want", params=auth(), json=TRACK).json()
    his = client.post("/api/want", params=BOB, json=TRACK).json()
    assert mine["track_id"] == his["track_id"], "трек один и тот же"

    with connect(client.app.state.settings.db_path) as conn:
        owners = [
            row["user_id"]
            for row in conn.execute("SELECT user_id FROM jobs WHERE kind = 'download' ORDER BY id")
        ]

    assert len(owners) == 2, "у каждого своя очередь на своём ПК"
    assert len(set(owners)) == 2
    assert bob.user_id in owners


def test_repeated_want_by_same_user_does_not_duplicate_job(client):
    """Дедупликация никуда не делась — она просто стала в пределах пользователя."""
    _want(client)
    _want(client)

    with connect(client.app.state.settings.db_path) as conn:
        jobs = conn.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"]

    assert jobs == 1


def test_worker_claims_only_own_jobs(client, secret_key):
    bob = add_bob(client, secret_key)

    mine = _want(client)
    his = client.post("/api/want", params=BOB, json=TRACK).json()["track_id"]

    my_job = client.get("/api/jobs/next", params=auth()).json()["job"]
    his_job = client.get("/api/jobs/next", params=BOB).json()["job"]

    assert my_job["id"] != his_job["id"]
    # Задания не повторяются: каждый воркер получил своё и только своё.
    assert client.get("/api/jobs/next", params=auth()).json()["job"] is None
    assert client.get("/api/jobs/next", params=BOB).json()["job"] is None

    with connect(client.app.state.settings.db_path) as conn:
        rows = {
            row["id"]: (row["user_id"], json.loads(row["payload"])["track_id"])
            for row in conn.execute("SELECT id, user_id, payload FROM jobs")
        }

    assert rows[my_job["id"]][0] != rows[his_job["id"]][0]
    assert {rows[my_job["id"]][1], rows[his_job["id"]][1]} == {mine, his}


def test_foreign_job_cannot_be_finished(client, secret_key):
    bob = add_bob(client, secret_key)
    client.post("/api/want", params=BOB, json=TRACK)
    his_job = client.get("/api/jobs/next", params=BOB).json()["job"]

    response = client.post(f"/api/jobs/{his_job['id']}", params=auth(), json={"state": "done"})

    assert response.json()["subsonic-response"]["error"]["code"] == 50
    with connect(client.app.state.settings.db_path) as conn:
        state = conn.execute(
            "SELECT state FROM jobs WHERE id = ?", (his_job["id"],)
        ).fetchone()["state"]
    assert state == "running", "чужой отчёт ничего не изменил"


def test_job_list_shows_only_own_jobs(client, secret_key):
    add_bob(client, secret_key)
    _want(client)
    client.post("/api/want", params=BOB, json=TRACK)

    mine = client.get("/api/jobs", params=auth()).json()["jobs"]
    his = client.get("/api/jobs", params=BOB).json()["jobs"]

    assert (len(mine), len(his)) == (1, 1)
    assert mine[0]["id"] != his[0]["id"]


def test_availability_shows_own_job_state(client, secret_key):
    """Чужое задание не должно выглядеть как моё «уже качается»."""
    add_bob(client, secret_key)
    track_id = client.post("/api/want", params=BOB, json=TRACK).json()["track_id"]

    his = client.get(f"/api/track/{track_id}/availability", params=BOB).json()
    mine = client.get(f"/api/track/{track_id}/availability", params=auth()).json()

    assert his["job"] == "pending"
    assert mine["job"] is None
    assert mine["available"] is False, "файла ещё нет"
