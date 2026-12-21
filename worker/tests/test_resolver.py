"""Выбор версии трека: без сети, на чистых функциях."""

from __future__ import annotations

import pytest

from worker.resolver import Candidate, build_queries, pick_best, score_candidate


def make(title: str, duration: int | None = 200, uploader: str | None = "Some Channel") -> Candidate:
    return Candidate(id="abc", title=title, duration=duration, uploader=uploader, url="https://y/abc")


def test_title_and_artist_match_wins():
    candidate = make("Сплин - Романс")
    assert score_candidate(candidate, "Сплин", "Романс", None) > 0


def test_wrong_title_is_rejected():
    candidate = make("Сплин - Выхода нет")
    assert score_candidate(candidate, "Сплин", "Романс", None) < 0


def test_wrong_artist_is_rejected():
    candidate = make("Кино - Романс")
    assert score_candidate(candidate, "Сплин", "Романс", None) < 0


def test_duration_mismatch_is_rejected():
    candidate = make("Сплин - Романс", duration=600)
    assert score_candidate(candidate, "Сплин", "Романс", 200) < 0


def test_close_duration_scores_higher():
    close = make("Сплин - Романс", duration=202)
    exact = score_candidate(close, "Сплин", "Романс", 200)
    far = score_candidate(make("Сплин - Романс", duration=240), "Сплин", "Романс", 200)
    assert exact > far


def test_uncensored_marker_adds_bonus():
    plain = score_candidate(make("Сплин - Романс"), "Сплин", "Романс", None)
    marked = score_candidate(make("Сплин - Романс (без цензуры)"), "Сплин", "Романс", None)
    assert marked > plain


def test_cover_and_live_are_penalised():
    normal = score_candidate(make("Сплин - Романс"), "Сплин", "Романс", None)
    cover = score_candidate(make("Сплин - Романс (cover)"), "Сплин", "Романс", None)
    live = score_candidate(make("Сплин - Романс (live)"), "Сплин", "Романс", None)
    assert cover < normal
    assert live < normal


def test_karaoke_and_instrumental_are_hard_rejected():
    """Регресс: караоке-версия проходила отбор, потому что была лишь штрафом."""
    karaoke = make("One More Time Karaoke Daft Punk", duration=320, uploader="Karaoke Hits")
    instrumental = make("Daft Punk - One More Time (Instrumental)", duration=320)
    minus = make("Daft Punk - One More Time минус", duration=320)

    assert score_candidate(karaoke, "Daft Punk", "One More Time", 320) < 0
    assert score_candidate(instrumental, "Daft Punk", "One More Time", 320) < 0
    assert score_candidate(minus, "Daft Punk", "One More Time", 320) < 0


def test_duration_is_used_when_known():
    """Регресс: длительность не передавалась в отбор вообще."""
    short = make("Daft Punk - One More Time", duration=30)
    assert score_candidate(short, "Daft Punk", "One More Time", 320) < 0


def test_official_channel_preferred():
    official = make("Daft Punk - One More Time (Official Video)", duration=320, uploader="Daft Punk")
    random_upload = make("Daft Punk - One More Time", duration=320, uploader="Random Uploads")
    assert score_candidate(official, "Daft Punk", "One More Time", 320) > score_candidate(
        random_upload, "Daft Punk", "One More Time", 320
    )


def test_pick_best_returns_highest_score():
    candidates = [
        make("Сплин - Романс (cover)", uploader="covers"),
        make("Сплин - Романс"),
        make("Сплин - Выхода нет"),
    ]
    best = pick_best(candidates, "Сплин", "Романс", None)
    assert best is not None
    assert "Романс" in best.title
    assert "cover" not in best.title


def test_pick_best_returns_none_when_nothing_matches():
    assert pick_best([make("Другая песня")], "Сплин", "Романс", None) is None
    assert pick_best([], "Сплин", "Романс", None) is None


def test_from_ytdlp_carries_compact_source_meta():
    entry = {
        "id": "vid1",
        "title": "Artist - Song",
        "duration": 215,
        "uploader": "Channel",
        "webpage_url": "https://www.youtube.com/watch?v=vid1",
        "tags": ["phonk", "official video", 123],
        "categories": ["Music"],
        "artist": "Artist",
        "track": "Song",
        "album": "Album",
        "release_date": "20250101",
        "release_year": 2025,
        "secret": "must not leak",
    }
    candidate = Candidate.from_ytdlp(entry)
    assert candidate.meta == {
        "id": "vid1",
        "title": "Artist - Song",
        "uploader": "Channel",
        "tags": ["phonk", "official video"],
        "categories": ["Music"],
        "duration": 215,
        "artist": "Artist",
        "track": "Song",
        "album": "Album",
        "release_date": "20250101",
        "release_year": 2025,
        "webpage_url": "https://www.youtube.com/watch?v=vid1",
    }


def test_queries_put_uncensored_first():
    queries = build_queries("Сплин", "Романс")
    assert queries[0].endswith("без цензуры")
    assert queries[1] == "Сплин Романс"


def test_ffmpeg_ready_needs_both_binaries(tmp_path):
    from worker.resolver import ffmpeg_ready

    assert ffmpeg_ready(None) is False
    assert ffmpeg_ready(str(tmp_path)) is False

    (tmp_path / "ffmpeg.exe").write_bytes(b"x")
    assert ffmpeg_ready(str(tmp_path)) is False, "без ffprobe yt-dlp не умеет постобработку"

    (tmp_path / "ffprobe.exe").write_bytes(b"x")
    assert ffmpeg_ready(str(tmp_path)) is True


def test_content_types_cover_known_formats():
    from worker.resolver import CONTENT_TYPES

    assert CONTENT_TYPES["mp3"] == "audio/mpeg"
    assert CONTENT_TYPES["m4a"] == "audio/mp4"
    assert CONTENT_TYPES["webm"] == "audio/webm"


def test_find_produced_prefers_expected_suffix(tmp_path):
    from worker.resolver import _find_produced

    (tmp_path / "song.m4a").write_bytes(b"a" * 10)
    (tmp_path / "song.mp3").write_bytes(b"b" * 5)
    assert _find_produced(tmp_path / "song.mp3", "mp3").name == "song.mp3"
    # Без ожидаемого суффикса берём самый крупный файл, а не первый попавшийся.
    assert _find_produced(tmp_path / "song.mp3", None).name == "song.m4a"


# --- порядок источников -------------------------------------------------------


def test_cyrillic_goes_to_hitmo_first():
    """Русский трек на YouTube легко подменяется цензурной радиоверсией."""
    from worker.resolver import SOURCE_HITMO, SOURCE_YTDLP, source_order

    assert source_order("Сплин", "Романс") == [SOURCE_HITMO, SOURCE_YTDLP]
    assert source_order("Ленинград", "90/60/90") == [SOURCE_HITMO, SOURCE_YTDLP]


def test_latin_goes_to_ytdlp_first():
    from worker.resolver import SOURCE_HITMO, SOURCE_YTDLP, source_order

    assert source_order("Daft Punk", "One More Time") == [SOURCE_YTDLP, SOURCE_HITMO]


def test_mixed_text_counts_as_cyrillic():
    from worker.resolver import SOURCE_HITMO, source_order

    assert source_order("Сплин feat. Bob", "Something")[0] == SOURCE_HITMO


def test_has_cyrillic_ignores_latin_and_digits():
    from worker.resolver import has_cyrillic

    assert has_cyrillic("Сплин") is True
    assert has_cyrillic("СПЛИН 90/60/90") is True
    assert has_cyrillic("Daft Punk 2001") is False
    assert has_cyrillic("") is False


def test_search_uses_the_second_source_when_the_first_finds_nothing(monkeypatch):
    from worker import resolver

    calls: list[str] = []

    def fake_hitmo(artist, title, expected_duration, limit, mirrors):
        calls.append("hitmo")
        return None

    fallback = Candidate(id="x", title="Романс", duration=205, uploader="Сплин", url="https://y/x")

    def fake_ytdlp(artist, title, expected_duration, limit, ffmpeg_dir):
        calls.append("yt-dlp")
        return fallback

    monkeypatch.setattr(resolver, "_search_hitmo", fake_hitmo)
    monkeypatch.setattr(resolver, "_search_ytdlp", fake_ytdlp)

    assert resolver.search("Сплин", "Романс") is fallback
    assert calls == ["hitmo", "yt-dlp"], "сначала HitMo, потом yt-dlp"


def test_search_stops_at_the_first_source_that_has_the_track(monkeypatch):
    from worker import resolver

    calls: list[str] = []
    found = Candidate(id="x", title="Song", duration=None, uploader="A", url="https://y/x")

    monkeypatch.setattr(
        resolver,
        "_search_ytdlp",
        lambda *args, **kwargs: calls.append("yt-dlp") or found,
    )
    monkeypatch.setattr(
        resolver, "_search_hitmo", lambda *args, **kwargs: pytest.fail("лишний источник")
    )

    assert resolver.search("Daft Punk", "One More Time") is found
    assert calls == ["yt-dlp"]


def test_search_returns_none_when_both_sources_are_empty(monkeypatch):
    from worker import resolver

    monkeypatch.setattr(resolver, "_search_hitmo", lambda *a, **k: None)
    monkeypatch.setattr(resolver, "_search_ytdlp", lambda *a, **k: None)
    assert resolver.search("Сплин", "Романс") is None


def test_download_routes_by_source(monkeypatch, tmp_path):
    from worker import resolver

    hitmo_calls: list[str] = []
    produced = tmp_path / "hitmo.mp3"
    produced.write_bytes(b"x")

    def fake_hitmo_download(url, destination):
        hitmo_calls.append(url)
        return produced, "mp3", "audio/mpeg"

    monkeypatch.setattr(resolver.hitmo, "download", fake_hitmo_download)
    monkeypatch.setattr(
        resolver, "_download_ytdlp", lambda *a, **k: pytest.fail("yt-dlp не при делах")
    )

    candidate = Candidate(
        id="1",
        title="Романс",
        duration=205,
        uploader="Сплин",
        url="https://ru.hitmoz.org/get/music/20101111/x_1.mp3",
        source=resolver.SOURCE_HITMO,
    )
    assert resolver.download_track(candidate, tmp_path / "out.mp3") == (
        produced,
        "mp3",
        "audio/mpeg",
    )
    assert hitmo_calls == ["https://ru.hitmoz.org/get/music/20101111/x_1.mp3"]


def test_download_keeps_ytdlp_for_default_candidates(monkeypatch, tmp_path):
    from worker import resolver

    monkeypatch.setattr(resolver.hitmo, "download", lambda *a, **k: pytest.fail("не HitMo"))
    monkeypatch.setattr(
        resolver, "_download_ytdlp", lambda candidate, destination, ffmpeg_dir=None: "yt"
    )

    candidate = Candidate(id="1", title="Song", duration=None, uploader="A", url="https://y/1")
    assert candidate.source == resolver.SOURCE_YTDLP
    assert resolver.download_track(candidate, tmp_path / "out.mp3") == "yt"

