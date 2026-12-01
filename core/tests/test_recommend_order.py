"""Порядок волны: баланс знакомого, потолок на артиста, соседство.

Требование простое и проверяемое со стороны: в первой десятке около четырёх
знакомых треков, с артиста не больше двух, и один и тот же артист не идёт
подряд. Если нового мало — список добирается знакомым, а не обрывается.
"""

from __future__ import annotations

import pytest

from app.recommend import order_wave, score_candidates


def cand(id_: str, artist: str, *, score: float = 1.0, tags=(), familiar: bool = False) -> dict:
    return {
        "id": id_,
        "artist_id": artist,
        "score": score,
        "tags": list(tags),
        "familiar": familiar,
    }


def artists_of(items: list[dict]) -> list[str]:
    return [item["artist_id"] for item in items]


def test_familiar_share_of_first_ten_is_about_forty_percent():
    fresh = [cand("n%d" % i, "new%d" % i, score=1.0) for i in range(20)]
    known = [cand("k%d" % i, "known%d" % i, score=0.9, familiar=True) for i in range(12)]

    wave = order_wave(fresh + known, 10)
    share = sum(1 for item in wave if item["familiar"])

    assert len(wave) == 10
    assert 3 <= share <= 5, share


def test_no_third_track_from_one_artist():
    wave = order_wave([cand("t%d" % i, "a") for i in range(6)], 10)

    assert artists_of(wave) == ["a", "a"]


def test_artist_never_repeats_back_to_back():
    """Жадный порядок поставил бы два сильных трека одного артиста подряд."""
    wave = order_wave(
        [
            cand("a1", "a", score=1.0),
            cand("a2", "a", score=0.99),
            cand("b1", "b", score=0.5),
        ],
        3,
    )

    artists = artists_of(wave)
    assert len(artists) == 3
    assert all(left != right for left, right in zip(artists, artists[1:])), artists


def test_short_pool_of_new_is_filled_with_familiar():
    known = [cand("k%d" % i, "known%d" % i, score=1.0, familiar=True) for i in range(10)]
    wave = order_wave(known + [cand("n0", "new0", score=0.5)], 10)

    assert len(wave) == 10
    assert sum(1 for item in wave if not item["familiar"]) == 1


def test_empty_and_zero_limit_are_empty():
    assert order_wave([], 10) == []
    assert order_wave([cand("a", "a")], 0) == []


def test_stronger_candidate_comes_first_when_nothing_else_binds():
    wave = order_wave(
        [cand("weak", "a", score=0.1), cand("strong", "b", score=0.9)],
        2,
    )
    assert [item["id"] for item in wave] == ["strong", "weak"]


def test_neighbour_with_shared_tag_jumps_ahead_of_stronger_one():
    """Плавность перехода важнее десятых долей оценки."""
    wave = order_wave(
        [
            cand("1", "a", score=1.0, tags=["rock"]),
            cand("2", "b", score=1.0, tags=["pop"]),
            cand("3", "c", score=0.9, tags=["rock"]),
        ],
        3,
    )
    order = [item["id"] for item in wave]
    assert order.index("3") < order.index("2"), order


def test_lookahead_can_be_disabled():
    wave = order_wave(
        [
            cand("1", "a", score=1.0, tags=["rock"]),
            cand("2", "b", score=1.0, tags=["pop"]),
            cand("3", "c", score=0.9, tags=["rock"]),
        ],
        3,
        lookahead=1,
    )
    assert [item["id"] for item in wave] == ["1", "2", "3"]


def test_max_per_artist_is_configurable():
    wave = order_wave([cand("t%d" % i, "a") for i in range(6)], 6, max_per_artist=4)
    assert len(wave) == 4


def test_unknown_fields_do_not_break_ordering():
    wave = order_wave([{"id": "x"}, {"id": "y", "artist": "band"}], 5)
    assert [item["id"] for item in wave] == ["x", "y"]


def test_scoring_marks_familiar_and_attaches_tags():
    tasted = score_candidates(
        [
            {"id": "1", "artist_id": "27", "title": "One"},
            {"id": "2", "artist_id": "99", "title": "Two"},
        ],
        {"artists": {"27": 4.0}, "tags": {"metal": 2.0}},
        {"27": ["metal", "rock"]},
        familiar_artists={"27"},
    )

    by_id = {item["id"]: item for item in tasted}
    assert by_id["1"]["familiar"] is True
    assert by_id["2"]["familiar"] is False
    assert by_id["1"]["tags"] == ["metal", "rock"]
    assert by_id["1"]["score"] > by_id["2"]["score"]


def test_scoring_survives_artist_without_taste_or_tags():
    scored = score_candidates([{"id": "1", "artist_id": "42"}], {"artists": {}, "tags": {}})
    assert scored[0]["score"] == pytest.approx(0.0)
    assert scored[0]["tags"] == []


def test_scoring_of_max_artist_is_one_regardless_of_scale():
    """Сотня лайков не должна давать оценку в сто раз больше: сравниваем вкус,
    а не количество действий."""
    small = score_candidates(
        [{"id": "a", "artist_id": "x"}], {"artists": {"x": 1.0}, "tags": {}}
    )
    big = score_candidates(
        [{"id": "a", "artist_id": "x"}], {"artists": {"x": 100.0}, "tags": {}}
    )
    assert small[0]["score"] == pytest.approx(big[0]["score"]) == pytest.approx(1.0)
