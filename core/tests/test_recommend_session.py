"""Живая сессия: якорь, штрафы, смена курса и срок жизни.

Главное требование: скипнутый трек не становится якорем ни при каких условиях.
Второе: сессия — это вечер, а не привычка, и через четыре часа она истекает.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.recommend import (
    SESSION_HOURS,
    SWITCH_AFTER_SKIPS,
    adjustment,
    apply_event,
    is_fresh,
    new_session,
)

T0 = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)
TAGS = {"ar_1": ["rock", "punk"]}


def event(kind: str, track: str = "tr_1", artist: str = "ar_1", tags=("rock",)) -> dict:
    return {"kind": kind, "track_id": track, "artist_id": artist, "tags": list(tags)}


def test_finished_track_becomes_the_anchor():
    state, switched = apply_event(new_session(T0), event("full"), T0)
    assert state["anchor"] == "tr_1"
    assert switched is False
    assert state["boosts"]["artist:ar_1"] == pytest.approx(0.3)
    assert state["boosts"]["tag:rock"] == pytest.approx(0.15)


def test_like_also_becomes_the_anchor():
    state, _ = apply_event(new_session(T0), event("like", track="tr_9"), T0)
    assert state["anchor"] == "tr_9"


def test_skipped_track_never_becomes_the_anchor():
    state, _ = apply_event(new_session(T0), event("skip", track="tr_bad"), T0)
    assert state["anchor"] is None
    assert "tr_bad" in state["skips"]
    assert state["penalties"]["artist:ar_1"] < 0


def test_skip_after_a_good_track_keeps_the_good_anchor():
    state, _ = apply_event(new_session(T0), event("full", track="tr_good"), T0)
    state, _ = apply_event(state, event("skip", track="tr_bad", artist="ar_2"), T0)
    assert state["anchor"] == "tr_good"


def test_second_skip_of_the_same_artist_bans_it_for_the_session():
    state, _ = apply_event(new_session(T0), event("skip", track="tr_1"), T0)
    assert state["banned"] == []

    state, _ = apply_event(state, event("skip", track="tr_2"), T0)

    assert state["banned"] == ["ar_1"]
    assert adjustment(state, "ar_1", ["rock"], T0) <= -2.0


def test_half_listened_is_neutral_and_does_not_count_as_a_skip():
    state, _ = apply_event(new_session(T0), event("full", track="tr_good"), T0)
    state, _ = apply_event(state, event("half", track="tr_meh", artist="ar_2"), T0)

    assert state["anchor"] == "tr_good"
    assert state["streak"] == 0
    assert state["artist_skips"].get("ar_2") is None
    assert state["penalties"]["artist:ar_2"] < 0


def test_three_skips_in_a_row_ask_for_a_new_direction_once():
    state = new_session(T0)
    flags = []
    for index in range(SWITCH_AFTER_SKIPS - 1):
        state, switched = apply_event(state, event("skip", track="tr_%d" % index, artist="ar_%d" % index), T0)
        flags.append(switched)
    assert flags == [False] * (SWITCH_AFTER_SKIPS - 1)

    state, switched = apply_event(state, event("skip", track="tr_9", artist="ar_9"), T0)
    assert switched is True

    state, switched = apply_event(state, event("skip", track="tr_10", artist="ar_10"), T0)
    assert switched is False, "курс меняется один раз, а не на каждом следующем скипе"


def test_a_good_track_resets_the_skip_streak():
    state, _ = apply_event(new_session(T0), event("skip", track="tr_1", artist="ar_1"), T0)
    state, _ = apply_event(new_session(T0), event("skip", track="tr_2", artist="ar_2"), T0)
    state, _ = apply_event(state, event("full", track="tr_ok", artist="ar_ok"), T0)
    state, switched = apply_event(state, event("skip", track="tr_3", artist="ar_3"), T0)
    assert switched is False


def test_dislike_weighs_more_than_a_skip_and_keeps_the_streak():
    skipped, _ = apply_event(new_session(T0), event("skip", track="tr_1", artist="ar_1"), T0)
    disliked, _ = apply_event(new_session(T0), event("dislike", track="tr_1", artist="ar_1"), T0)

    assert disliked["penalties"]["artist:ar_1"] < skipped["penalties"]["artist:ar_1"]
    assert disliked["streak"] == 0


def test_session_expires_after_four_hours():
    state, _ = apply_event(new_session(T0), event("full", track="tr_good"), T0)

    assert is_fresh(state, T0 + timedelta(hours=SESSION_HOURS)) is True
    assert is_fresh(state, T0 + timedelta(hours=SESSION_HOURS, seconds=1)) is False

    later, _ = apply_event(state, event("skip", track="tr_new", artist="ar_2"), T0 + timedelta(hours=5))
    assert later["anchor"] is None, "вчерашний вечер не тянется в новый"
    assert "artist:ar_1" not in later["boosts"]


def test_broken_timestamp_is_treated_as_expired():
    assert is_fresh({"started_at": "не дата"}, T0) is False
    assert is_fresh({}, T0) is False


def test_unknown_kind_changes_nothing_but_the_clock():
    state, switched = apply_event(new_session(T0), {"kind": "что-то"}, T0)
    assert switched is False
    assert state["anchor"] is None
    assert state["boosts"] == {}
    assert state["penalties"] == {}
    assert state["skips"] == []


def test_adjustment_is_zero_without_a_session():
    assert adjustment(None, "ar_1", ["rock"], T0) == 0.0
    assert adjustment(new_session(T0), "ar_1", ["rock"], T0) == 0.0


def test_adjustment_adds_boost_and_penalty_of_artist_and_tags():
    state = new_session(T0)
    state, _ = apply_event(state, event("full", track="tr_1", artist="ar_1", tags=["rock"]), T0)
    state, _ = apply_event(state, event("skip", track="tr_2", artist="ar_2", tags=["punk"]), T0)

    # ar_1 + rock дают плюс, punk — минус, чужой трек с меткой rock получает плюс.
    assert adjustment(state, "ar_1", ["rock"], T0) > 0
    assert adjustment(state, "ar_3", ["punk"], T0) < 0


def test_state_survives_json_round_trip():
    """Сессия лежит в базе строкой JSON — datetime внутри всё бы сломал."""
    import json

    state, _ = apply_event(new_session(T0), event("full"), T0)
    restored = json.loads(json.dumps(state))

    assert is_fresh(restored, T0 + timedelta(hours=1))
    assert restored["anchor"] == "tr_1"
