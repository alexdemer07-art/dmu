"""Метаданные YouTube: чистый отбор и безопасный вызов yt-dlp."""

from __future__ import annotations

import json
import subprocess

from app import youtube_meta


def entry(video_id: str, title: str, uploader: str = "Artist", duration: int = 200, **extra) -> dict:
    return {
        "id": video_id,
        "title": title,
        "uploader": uploader,
        "duration": duration,
        **extra,
    }


def test_pick_candidate_prefers_original_and_rejects_karaoke_cover_slowed():
    entries = [
        entry("bad-karaoke", "Artist - Song (Karaoke)", "Karaoke Hits"),
        entry("bad-cover", "Artist - Song (cover)"),
        entry("bad-slowed", "Artist - Song (slowed + reverb)"),
        entry("bad-instrumental", "Artist - Song (instrumental)"),
        entry("bad-minus", "Artist - Song минус"),
        entry("bad-artist", "Other - Song",
              uploader="Other"),
        entry("bad-duration", "Artist - Song", duration=600),
        entry("official", "Artist - Song (Official Video)", duration=201, tags=["phonk"]),
        entry("upload", "Artist - Song", duration=220),
    ]
    best = youtube_meta.pick_candidate(entries, "Artist", "Song", 200)
    assert best is not None
    assert best["id"] == "official"

    only_bad = [entry("cover", "Artist - Song (cover)")]
    assert youtube_meta.pick_candidate(only_bad, "Artist", "Song", 200) is None
    assert youtube_meta.pick_candidate([], "Artist", "Song", 200) is None
    assert youtube_meta.pick_candidate("junk", "Artist", "Song", 200) is None


def test_pick_candidate_live_and_remix_are_penalised_but_not_always_rejected():
    original = entry("orig", "Artist - Song", duration=200)
    remix = entry("remix", "Artist - Song (remix)", duration=200)
    live = entry("live", "Artist - Song (live)", duration=200)
    assert youtube_meta.pick_candidate([remix, live, original], "Artist", "Song", 200)["id"] == "orig"
    # Если есть только ремикс, он не отбрасывается жёстко.
    assert youtube_meta.pick_candidate([remix], "Artist", "Song", 200)["id"] == "remix"


def test_ytdlp_command_is_metadata_only_search():
    command = youtube_meta.ytdlp_command("  Artist   Song  ")
    assert "--dump-single-json" in command
    assert "--skip-download" in command
    assert "--no-playlist" in command
    assert command[-1] == f"ytsearch{youtube_meta.SEARCH_LIMIT}:Artist Song"


def test_fetch_meta_parses_search_json_and_sanitizes(monkeypatch):
    payload = {
        "entries": [
            entry(
                "vid1",
                "Artist - Song (Official Audio)",
                duration=201,
                tags=["phonk", "official video"],
                categories=["Music"],
                artist="Artist",
                track="Song",
                album="Album",
                release_date="20250101",
                webpage_url="https://www.youtube.com/watch?v=vid1",
                secret="drop me",
            )
        ]
    }

    class Done:
        returncode = 0
        stdout = json.dumps(payload)
        stderr = ""

    seen = []

    def fake_run(command, **kwargs):
        seen.append(command)
        return Done()

    monkeypatch.setattr(youtube_meta.subprocess, "run", fake_run)
    meta = youtube_meta.fetch_meta("Artist", "Song", 200)
    assert meta is not None
    assert meta["id"] == "vid1"
    assert meta["tags"] == ["phonk", "official video"]
    assert meta["categories"] == ["Music"]
    assert meta["artist"] == "Artist"
    assert meta["track"] == "Song"
    assert "secret" not in meta
    assert len(seen) == 1


def test_fetch_meta_parses_partial_json_even_when_exit_code_is_nonzero(monkeypatch):
    """`--ignore-errors` возвращает код 1 из-за одного битого ролика, но JSON
    в stdout при этом валидный: выбрасывать всю выдачу нельзя, иначе обогащение
    вечно падает на каждом треке и молотит yt-dlp в фоне."""
    payload = {
        "entries": [
            {"id": "dead", "_type": "url"},
            entry("vid1", "Artist - Song (Official Audio)", duration=201, tags=["phonk"]),
        ]
    }

    class Partial:
        returncode = 1
        stdout = json.dumps(payload)
        stderr = "ERROR: [youtube] dead: This video is not available"

    monkeypatch.setattr(youtube_meta.subprocess, "run", lambda *a, **k: Partial())
    meta = youtube_meta.fetch_meta("Artist", "Song", 200)
    assert meta is not None
    assert meta["id"] == "vid1"
    assert meta["tags"] == ["phonk"]


def test_fetch_meta_returns_none_on_failures(monkeypatch):
    class Done:
        returncode = 0
        stdout = "not json"
        stderr = ""

    monkeypatch.setattr(youtube_meta.subprocess, "run", lambda *a, **k: Done())
    assert youtube_meta.fetch_meta("Artist", "Song") is None

    class Failed:
        returncode = 1
        stdout = ""
        stderr = ""

    monkeypatch.setattr(youtube_meta.subprocess, "run", lambda *a, **k: Failed())
    assert youtube_meta.fetch_meta("Artist", "Song") is None

    class BadPartial:
        returncode = 1
        stdout = "not json"
        stderr = "ERROR"

    monkeypatch.setattr(youtube_meta.subprocess, "run", lambda *a, **k: BadPartial())
    assert youtube_meta.fetch_meta("Artist", "Song") is None

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="yt-dlp", timeout=1)

    monkeypatch.setattr(youtube_meta.subprocess, "run", timeout)
    assert youtube_meta.fetch_meta("Artist", "Song") is None

    def os_error(*args, **kwargs):
        raise OSError("no binary")

    monkeypatch.setattr(youtube_meta.subprocess, "run", os_error)
    assert youtube_meta.fetch_meta("Artist", "Song") is None
    assert youtube_meta.fetch_meta("", "") is None


def test_fetch_meta_valid_search_without_match_is_a_short_empty_answer(monkeypatch):
    payload = {"entries": [entry("other", "Someone Else - Different", "Other")]}

    class Done:
        returncode = 0
        stdout = json.dumps(payload)
        stderr = ""

    monkeypatch.setattr(youtube_meta.subprocess, "run", lambda *a, **k: Done())
    assert youtube_meta.fetch_meta("Artist", "Song") == {"status": "no_match"}
