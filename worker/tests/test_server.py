"""HTTP-сервер воркера: отдача файлов по треку и по хешу."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from worker.index import Index
from worker.server import build_app

TRACK_ID = "tr_1"
BLOB = "a" * 64


@pytest.fixture()
def app_and_library(tmp_path):
    library = tmp_path / "library"
    track = library / "Tester" / "Album" / "01 - Song.mp3"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"ID3" + b"\x00" * 100)

    index = Index(tmp_path / "index.json")
    index.add(TRACK_ID, track, BLOB, track.stat().st_size, "mp3", 200)

    return build_app(index, library, peer_id="pr_test"), track


def test_healthz(app_and_library):
    app, _ = app_and_library
    body = TestClient(app).get("/healthz").json()
    assert body["status"] == "ok"
    assert body["peer_id"] == "pr_test"
    assert body["tracks"] == 1


def test_stream_returns_file(app_and_library):
    app, track = app_and_library
    response = TestClient(app).get(f"/stream/{TRACK_ID}")
    assert response.status_code == 200
    assert response.content == track.read_bytes()
    assert response.headers["accept-ranges"] == "bytes"


def test_download_has_filename(app_and_library):
    app, _ = app_and_library
    response = TestClient(app).get(f"/download/{TRACK_ID}")
    assert response.status_code == 200
    # Starlette отдаёт имя по RFC 5987, с процентным кодированием.
    disposition = response.headers.get("content-disposition", "")
    assert "filename*=utf-8''" in disposition
    assert "01%20-%20Song.mp3" in disposition


def test_blob_by_hash(app_and_library):
    app, track = app_and_library
    response = TestClient(app).get(f"/blob/{BLOB}")
    assert response.status_code == 200
    assert response.content == track.read_bytes()


def test_unknown_track_is_404(app_and_library):
    app, _ = app_and_library
    assert TestClient(app).get("/stream/tr_nope").status_code == 404
    assert TestClient(app).get(f"/blob/{'f' * 64}").status_code == 404


def test_range_request_is_honoured(app_and_library):
    app, _ = app_and_library
    response = TestClient(app).get(f"/stream/{TRACK_ID}", headers={"range": "bytes=0-2"})
    assert response.status_code == 206
    assert response.content == b"ID3"
