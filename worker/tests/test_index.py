"""Индекс воркера: что где лежит, и переживает ли он перезапуск."""

from __future__ import annotations

from pathlib import Path

from worker.index import Index


def test_add_and_lookup(tmp_path):
    index = Index(tmp_path / "index.json")
    index.add("tr_1", Path("C:/Music/A/01.mp3"), "a" * 64, 1000, "mp3", 200)

    assert index.path_for_track("tr_1") == Path("C:/Music/A/01.mp3")
    assert index.path_for_hash("a" * 64) == Path("C:/Music/A/01.mp3")
    assert index.hashes() == ["a" * 64]
    assert len(index) == 1


def test_missing_lookups_return_none(tmp_path):
    index = Index(tmp_path / "index.json")
    assert index.path_for_track("nope") is None
    assert index.path_for_hash("f" * 64) is None


def test_state_survives_reload(tmp_path):
    path = tmp_path / "state" / "index.json"
    index = Index(path)
    index.set_peer_id("pr_1234")
    index.add("tr_1", Path("/m/1.mp3"), "b" * 64, 10, "mp3", 100)

    again = Index(path)
    assert again.peer_id == "pr_1234"
    assert again.path_for_track("tr_1") == Path("/m/1.mp3")


def test_remove_clears_hash(tmp_path):
    index = Index(tmp_path / "index.json")
    index.add("tr_1", Path("/m/1.mp3"), "c" * 64, 10, "mp3", 100)
    index.remove("tr_1")
    assert index.path_for_hash("c" * 64) is None
    assert len(index) == 0


def test_shares_include_track_id(tmp_path):
    index = Index(tmp_path / "index.json")
    index.add("tr_9", Path("/m/9.mp3"), "d" * 64, 42, "mp3", 111)

    assert index.shares() == [
        {"hash": "d" * 64, "size": 42, "suffix": "mp3", "duration": 111, "track_id": "tr_9"}
    ]


def test_broken_file_does_not_crash(tmp_path):
    path = tmp_path / "index.json"
    path.write_text("{ это не json", encoding="utf-8")
    index = Index(path)
    assert index.peer_id is None
    assert len(index) == 0
