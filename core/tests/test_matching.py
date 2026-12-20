"""Чистые правила идентичности трека: нормализация, ключ, окно длительности, канон."""

from __future__ import annotations

from app import matching


def test_normalization_case_yo_punctuation_and_spaces():
    assert matching.normalize_text("  Ёжик,  Мой   Друг! ") == "ежик мой друг"
    assert matching.track_key("Animal ДжаZ", "Три полоски") == (
        "animal джаz",
        "три полоски",
    )


def test_title_strips_edition_markers_but_keeps_remix():
    base = matching.track_key("Animal ДжаZ", "Три полоски")
    assert matching.track_key("Animal ДжаZ", "Три полоски (Remastered 2011)") == base
    assert matching.track_key("Animal ДжаZ", "Три полоски (Live at Wembley)") == base
    assert matching.track_key("Animal ДжаZ", "Три полоски - Radio Edit") == base
    assert matching.track_key("Animal ДжаZ", "Три полоски (Krot Remix)") != base
    assert matching.track_key("Другой Артист", "Три полоски") != base


def test_remastered_and_album_versions_match_by_key():
    album = matching.track_key("Animal ДжаZ", "Три полоски")
    remaster = matching.track_key("Animal ДжаZ", "Три полоски (Remastered)")
    assert album == remaster


def test_duration_window_matches_the_example_and_boundaries():
    # 231 (сингл) и 263 (альбом) из живого Deezer: разница 32 с внутри окна.
    assert matching.duration_match(231, 263)
    # Ровно 45 секунд (пока 15% меньше) — ещё совпадение.
    assert matching.duration_match(200, 245)
    # На секунду больше — уже разные треки.
    assert not matching.duration_match(200, 246)
    # Когда 15% больше 45 с, работает доля: 69 = 15% от 460.
    assert matching.duration_match(391, 460)
    assert not matching.duration_match(390, 460)


def test_missing_duration_matches_by_artist_and_title_only():
    assert matching.duration_match(None, 200)
    assert matching.duration_match(200, None)
    assert matching.duration_match(None, None)
    assert matching.duration_match(0, 200)


def test_canonical_prefers_more_links_then_file_then_earlier_then_id():
    best = {
        "track_id": "tr_a",
        "links": 5,
        "has_file": False,
        "created_at": "2026-01-02",
    }
    more_file = {
        "track_id": "tr_b",
        "links": 5,
        "has_file": True,
        "created_at": "2026-01-03",
    }
    fewer = {
        "track_id": "tr_c",
        "links": 4,
        "has_file": True,
        "created_at": "2025-01-01",
    }
    assert matching.pick_canonical([best, more_file, fewer])["track_id"] == "tr_b"

    earlier = {
        "track_id": "tr_d",
        "links": 5,
        "has_file": True,
        "created_at": "2026-01-01",
    }
    assert matching.pick_canonical([more_file, earlier])["track_id"] == "tr_d"

    smaller = dict(earlier, track_id="tr_0")
    assert matching.pick_canonical([earlier, smaller])["track_id"] == "tr_0"
    assert matching.pick_canonical([]) is None
