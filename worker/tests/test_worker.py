"""Пульс воркера: полный список только при изменении, секрет узла в индексе."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from worker.config import WorkerSettings
from worker.index import Index
from worker.main import Worker


class FakeClient:
    def __init__(self):
        self.calls = []
        self.register_calls = 0
        self.register_args = []
        self.fail_with = None

    def register_peer(self, name, endpoint=None, tunnel_url=None, tunnel_port=None):
        self.register_calls += 1
        self.register_args.append(
            {
                "name": name,
                "endpoint": endpoint,
                "tunnel_url": tunnel_url,
                "tunnel_port": tunnel_port,
            }
        )
        return {"peer_id": f"pr_{self.register_calls}", "peer_secret": "sekret"}

    def have(self, peer_id, secret, shares, endpoint, full=True, tunnel_url=None, tunnel_port=None):
        if self.fail_with:
            raise RuntimeError(self.fail_with)
        self.calls.append(
            {
                "peer_id": peer_id,
                "secret": secret,
                "shares": shares,
                "full": full,
                "endpoint": endpoint,
                "tunnel_url": tunnel_url,
                "tunnel_port": tunnel_port,
            }
        )
        return {"status": "ok"}


def make_settings(tmp_path, **overrides) -> WorkerSettings:
    settings = WorkerSettings(
        vps_url="https://music.example",
        user="demer",
        password="secret",
        library=tmp_path / "library",
        state_dir=tmp_path / "state",
        peer_name="test-pc",
        public_endpoint=None,
        port=8090,
        poll_seconds=20,
        ffmpeg_dir=None,
    )
    return replace(settings, **overrides) if overrides else settings


@pytest.fixture()
def worker(tmp_path):
    return Worker(make_settings(tmp_path), client=FakeClient())


def test_first_heartbeat_sends_full_list(worker, tmp_path):
    worker.index.add("tr_1", tmp_path / "a.mp3", "a" * 64, 10, "mp3", 100)

    worker.heartbeat()

    call = worker.client.calls[0]
    assert call["full"] is True
    assert call["shares"][0]["hash"] == "a" * 64
    assert call["secret"] == "sekret"


def test_second_heartbeat_is_empty_when_nothing_changed(worker, tmp_path):
    worker.index.add("tr_1", tmp_path / "a.mp3", "a" * 64, 10, "mp3", 100)

    worker.heartbeat()
    worker.heartbeat()

    assert worker.client.calls[1]["full"] is False
    assert worker.client.calls[1]["shares"] == [], "неизменённый список не пересылается"


def test_heartbeat_after_new_track_sends_full_list_again(worker, tmp_path):
    worker.index.add("tr_1", tmp_path / "a.mp3", "a" * 64, 10, "mp3", 100)
    worker.heartbeat()

    worker.index.add("tr_2", tmp_path / "b.mp3", "b" * 64, 10, "mp3", 100)
    worker.heartbeat()

    assert worker.client.calls[1]["full"] is True
    assert len(worker.client.calls[1]["shares"]) == 2


def test_peer_is_registered_once(worker):
    worker.heartbeat()
    worker.heartbeat()
    assert worker.client.register_calls == 1
    assert worker.index.peer_id == "pr_1"
    assert worker.index.peer_secret == "sekret"


def test_secret_survives_restart(tmp_path):
    path = tmp_path / "index.json"
    index = Index(path)
    index.set_peer("pr_x", "top-secret")

    again = Index(path)
    assert again.peer_id == "pr_x"
    assert again.peer_secret == "top-secret"


def test_tunnel_is_reported_on_register_and_pulse(tmp_path):
    settings = make_settings(
        tmp_path, tunnel_url="https://music.example", tunnel_port=18090
    )
    worker = Worker(settings, client=FakeClient())

    worker.heartbeat()

    assert worker.client.register_args[0]["tunnel_url"] == "https://music.example"
    assert worker.client.register_args[0]["tunnel_port"] == 18090
    assert worker.client.calls[0]["tunnel_url"] == "https://music.example"
    assert worker.client.calls[0]["tunnel_port"] == 18090


def test_tunnel_port_without_url_is_reported(tmp_path):
    worker = Worker(make_settings(tmp_path, tunnel_port=18091), client=FakeClient())

    worker.heartbeat()

    assert worker.client.register_args[0]["tunnel_port"] == 18091
    assert worker.client.register_args[0]["tunnel_url"] is None


def test_no_tunnel_settings_means_no_tunnel_fields(worker):
    worker.heartbeat()

    assert worker.client.register_args[0] == {
        "name": "test-pc",
        "endpoint": None,
        "tunnel_url": None,
        "tunnel_port": None,
    }
    assert worker.client.calls[0]["tunnel_port"] is None
    assert worker.client.calls[0]["tunnel_url"] is None


def _fake_download(tmp_path, monkeypatch):
    from worker import resolver

    settings = replace(make_settings(tmp_path), p2p=False)
    worker = Worker(settings, client=FakeClient())
    produced = settings.state_dir / "tmp" / "tr_1.m4a"
    produced.parent.mkdir(parents=True, exist_ok=True)
    produced.write_bytes(b"audio")
    monkeypatch.setattr(
        resolver,
        "download_track",
        lambda candidate, destination, ffmpeg_dir=None: (produced, "m4a", "audio/mp4"),
    )
    return worker, resolver


def test_process_reports_source_meta_from_ytdlp(tmp_path, monkeypatch):
    worker, resolver = _fake_download(tmp_path, monkeypatch)
    candidate = resolver.Candidate(
        id="vid",
        title="Artist - Song",
        duration=200,
        uploader="Channel",
        url="https://y/vid",
        meta={"id": "vid", "title": "Song", "tags": ["phonk"]},
    )
    monkeypatch.setattr(resolver, "search", lambda *args, **kwargs: candidate)

    result = worker.process(
        {"track_id": "tr_1", "title": "Song", "artist": "Artist", "duration": 200}
    )

    assert result["state"] == "done"
    assert result["provider"] == "yt-dlp"
    assert result["source_meta"] == {"id": "vid", "title": "Song", "tags": ["phonk"]}


def test_process_reports_no_source_meta_for_hitmo(tmp_path, monkeypatch):
    worker, resolver = _fake_download(tmp_path, monkeypatch)
    candidate = resolver.Candidate(
        id="h1",
        title="Song",
        duration=200,
        uploader="Artist",
        url="https://hitmo/1",
        source=resolver.SOURCE_HITMO,
    )
    monkeypatch.setattr(resolver, "search", lambda *args, **kwargs: candidate)

    result = worker.process(
        {"track_id": "tr_1", "title": "Song", "artist": "Artist", "duration": 200}
    )

    assert result["state"] == "done"
    assert result["provider"] == "hitmo"
    assert result["source_meta"] is None
