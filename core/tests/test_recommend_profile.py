"""Профиль вкуса: веса действий, старение и метки.

Проверяем требование, а не реализацию: «дослушать важнее лайка», «старое
слабеет», «повтор не заменяет вкус», «артист без меток не выпадает».
"""

from __future__ import annotations

import math

import pytest

from app.recommend import HALF_LIFE_DAYS, decay, profile


def act(artist: str, kind: str, age_days: float = 0.0) -> dict:
    return {"artist_id": artist, "kind": kind, "age_days": age_days}


def weights(source: dict) -> dict:
    return source["artists"]


def test_each_action_has_its_weight():
    source = profile(
        [
            act("a", "full"),
            act("b", "half"),
            act("c", "like"),
            act("d", "skip"),
            act("e", "dislike"),
        ]
    )
    assert weights(source) == {
        "a": 2.0,
        "b": 1.5,
        "c": 1.0,
        "d": -1.0,
        "e": -5.0,
    }


def test_full_listen_outweighs_half_which_outweighs_like():
    w = weights(profile([act("a", "full"), act("b", "half"), act("c", "like")]))
    assert w["a"] > w["b"] > w["c"] > 0


def test_two_month_old_action_weighs_half():
    fresh = weights(profile([act("a", "like", 0.0)]))["a"]
    old = weights(profile([act("a", "like", HALF_LIFE_DAYS)]))["a"]
    assert old == pytest.approx(fresh / 2, rel=1e-9)


def test_decay_never_grows_and_rejects_bad_half_life():
    assert decay(-30) == pytest.approx(1.0)
    assert decay(0) == pytest.approx(1.0)
    assert decay(120) < decay(60) < decay(0)

    with pytest.raises(ValueError):
        decay(1, half_life_days=0)


def test_ten_likes_do_not_equal_ten_times_one_like():
    one = weights(profile([act("a", "like")]))["a"]
    ten = weights(profile([act("a", "like")] * 10))["a"]

    assert ten > one, "повторы всё-таки что-то значат"
    assert ten < one * 10, "но не линейно: иначе один артист вытеснит вкус"


def test_repeat_decay_applies_to_listens_not_to_skips():
    plays = weights(profile([act("a", "full")] * 4))["a"]
    assert plays < 4 * 2.0

    skips = weights(profile([act("b", "skip")] * 3))["b"]
    assert skips == pytest.approx(-3.0)


def test_tags_split_evenly_between_an_artist_tags():
    source = profile([act("a", "full")], {"a": ["rock", "metal"]})
    assert source["tags"] == pytest.approx({"rock": 1.0, "metal": 1.0})


def test_artist_without_tags_keeps_weight_but_gives_none():
    source = profile([act("a", "like"), act("b", "like")], {"a": ["punk"]})
    assert weights(source)["b"] == pytest.approx(1.0)
    assert source["tags"] == pytest.approx({"punk": 1.0})


def test_profile_does_not_depend_on_input_order():
    actions = [
        act("a", "like", 10),
        act("a", "like", 1),
        act("a", "full", 5),
        act("b", "skip", 2),
    ]
    forward = profile(actions)
    backward = profile(list(reversed(actions)))
    assert weights(forward) == pytest.approx(weights(backward))
    assert forward["tags"] == backward["tags"]


def test_unknown_kind_and_empty_artist_are_ignored():
    source = profile(
        [
            {"artist_id": "a", "kind": "wat"},
            {"artist_id": "", "kind": "like"},
            {"kind": "like"},
        ]
    )
    assert source == {"artists": {}, "tags": {}}


def test_negative_artist_pulls_its_tags_down():
    source = profile([act("a", "full"), act("b", "skip")], {"a": ["rock"], "b": ["rock"]})
    assert source["tags"]["rock"] == pytest.approx(2.0 - 1.0)


def test_no_actions_is_an_empty_profile():
    assert profile([]) == {"artists": {}, "tags": {}}


def test_nan_free_for_absurd_age():
    """Мусорный возраст не должен давать NaN: деление на бесконечность тихое."""
    assert math.isfinite(weights(profile([act("a", "like", 1e9)]))["a"])


def test_track_tags_override_artist_tags_per_action_and_fallback():
    actions = [
        {"artist_id": "a", "track_id": "tr_1", "kind": "full", "age_days": 0.0},
        {"artist_id": "a", "track_id": "tr_2", "kind": "full", "age_days": 0.0},
        {"artist_id": "a", "track_id": "tr_3", "kind": "like", "age_days": 0.0},
    ]
    source = profile(
        actions,
        {"a": ["rock"]},
        tags_by_track={"tr_1": ["phonk"], "tr_2": ["pop"]},
    )
    assert source["tags"]["phonk"] > source["tags"]["pop"] > source["tags"]["rock"] > 0
    assert source["tags"]["phonk"] == pytest.approx(2.0)
    assert source["tags"]["pop"] == pytest.approx(2.0 / math.sqrt(2))
    assert source["tags"]["rock"] == pytest.approx(1.0 / math.sqrt(3))
