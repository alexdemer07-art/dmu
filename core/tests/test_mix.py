"""Планировщик состава волны: квоты 80/20, 5% избранного и разнообразие.

Чистые функции без сети и базы: все границы проверяются таблицей, а не
надеждой. Особенно важно, что при нехватке «новых» планировщик возвращает
дефицит, а не тихо укорачивает список и не добивает ядро чужими жанрами.
"""

from __future__ import annotations

import pytest

from app import mix

ROCK = "Rock & Alternative"
POP = "Pop"


def cand(
    track_id: str,
    *,
    artist: str | None = None,
    title: str | None = None,
    umbrellas=(ROCK,),
    familiar: bool = False,
    favorite: bool = False,
    score: float = 0.0,
) -> dict:
    artist_name = artist or f"Artist {track_id}"
    return {
        "id": str(track_id),
        "artist": artist_name,
        "artist_id": f"ar_{artist_name}",
        "title": title or f"Song {track_id}",
        "umbrellas": list(umbrellas),
        "familiar": familiar,
        "favorite": favorite,
        "score": score,
    }


def classify(item: dict) -> str:
    if item["favorite"]:
        return "favorite"
    if POP in item["umbrellas"]:
        return "explore"
    return "familiar" if item["familiar"] else "new"


def counts(result: dict) -> dict[str, int]:
    out = {"favorite": 0, "familiar": 0, "new": 0, "explore": 0}
    for item in result["tracks"]:
        out[classify(item)] += 1
    return out


def test_quotas_match_agreement():
    q50 = mix.quotas(50)
    assert q50["core"] == 40
    assert q50["explore"] == 10
    assert q50["favorite"] == 3
    assert q50["new"] == 19

    q30 = mix.quotas(30)
    assert q30["core"] == 24
    assert q30["explore"] == 6
    assert q30["favorite"] == 2
    assert q30["new"] == 11


def test_core_umbrellas_takes_top_weight_until_coverage():
    weights = {
        "Rock & Alternative": 60.0,
        "Hip-Hop & R&B": 25.0,
        "Electronic": 10.0,
        "Pop": 5.0,
    }
    assert mix.core_umbrellas(weights) == ["Rock & Alternative", "Hip-Hop & R&B"]
    assert mix.core_umbrellas({"Rock & Alternative": 10.0, "Pop": -5.0}) == [
        "Rock & Alternative"
    ]
    assert mix.core_umbrellas({}) == []
    assert mix.core_umbrellas({"Pop": 0.0}) == []


def test_empty_profile_asks_for_chart_onboarding():
    result = mix.compose([cand("1")], 50, core_families=())
    assert result["onboarding"] is True
    assert result["tracks"] == []
    assert result["deficits"] == {"core": 0, "new": 0, "explore": 0}


def test_50_tracks_full_quotas_and_spread():
    candidates = (
        [cand(f"fav{i}", favorite=True) for i in range(5)]
        + [cand(f"fam{i}", familiar=True) for i in range(25)]
        + [cand(f"new{i}") for i in range(30)]
        + [cand(f"exp{i}", umbrellas=(POP,)) for i in range(15)]
    )

    result = mix.compose(candidates, 50, core_families={ROCK})

    assert len(result["tracks"]) == 50
    assert counts(result) == {"favorite": 3, "familiar": 18, "new": 19, "explore": 10}
    assert result["deficits"] == {"core": 0, "new": 0, "explore": 0}
    assert result["onboarding"] is False

    labels = [classify(item) for item in result["tracks"]]
    explore_idx = [i for i, label in enumerate(labels) if label == "explore"]
    assert explore_idx[0] >= 1 and explore_idx[-1] - explore_idx[0] >= 35
    assert max(b - a for a, b in zip(explore_idx, explore_idx[1:])) <= 8
    favorite_idx = [i for i, label in enumerate(labels) if label == "favorite"]
    assert favorite_idx[-1] - favorite_idx[0] >= 20, "избранное вкраплено, а не блоком"
    core_labels = [label for label in labels if label in ("familiar", "new")]
    max_run = 1
    run = 1
    for prev, cur in zip(core_labels, core_labels[1:]):
        run = run + 1 if cur == prev else 1
        max_run = max(max_run, run)
    assert max_run <= 3, "знакомые и новые чередуются, а не идут половинами"


def test_30_tracks_full_quotas():
    candidates = (
        [cand(f"fav{i}", favorite=True) for i in range(5)]
        + [cand(f"fam{i}", familiar=True) for i in range(25)]
        + [cand(f"new{i}") for i in range(30)]
        + [cand(f"exp{i}", umbrellas=(POP,)) for i in range(15)]
    )

    result = mix.compose(candidates, 30, core_families={ROCK})

    assert len(result["tracks"]) == 30
    assert counts(result) == {"favorite": 2, "familiar": 11, "new": 11, "explore": 6}
    assert result["deficits"] == {"core": 0, "new": 0, "explore": 0}


def test_familiar_shortage_fills_with_new_only():
    candidates = (
        [cand(f"fav{i}", favorite=True) for i in range(5)]
        + [cand(f"fam{i}", familiar=True) for i in range(5)]
        + [cand(f"new{i}") for i in range(100)]
        + [cand(f"exp{i}", umbrellas=(POP,)) for i in range(20)]
    )

    result = mix.compose(candidates, 50, core_families={ROCK})

    assert len(result["tracks"]) == 50
    assert counts(result) == {"favorite": 3, "familiar": 5, "new": 32, "explore": 10}
    assert result["deficits"] == {"core": 0, "new": 0, "explore": 0}


def test_new_shortage_returns_deficits_and_never_uses_foreign():
    candidates = (
        [cand(f"fav{i}", favorite=True) for i in range(5)]
        + [cand(f"fam{i}", familiar=True) for i in range(50)]
        + [cand(f"new{i}") for i in range(10)]
        + [cand(f"exp{i}", umbrellas=(POP,)) for i in range(50)]
    )

    result = mix.compose(candidates, 50, core_families={ROCK})

    assert counts(result) == {"favorite": 3, "familiar": 18, "new": 10, "explore": 10}
    assert len(result["tracks"]) == 41
    assert result["deficits"] == {"core": 9, "new": 9, "explore": 0}
    assert counts(result)["explore"] <= 10, "чужой жанр не добивает ядро"


def test_favorite_shortage_returns_slots_to_regular_core():
    candidates = (
        [cand("fav0", favorite=True)]
        + [cand(f"fam{i}", familiar=True) for i in range(50)]
        + [cand(f"new{i}") for i in range(100)]
        + [cand(f"exp{i}", umbrellas=(POP,)) for i in range(20)]
    )

    result = mix.compose(candidates, 50, core_families={ROCK})

    assert len(result["tracks"]) == 50
    assert counts(result) == {"favorite": 1, "familiar": 19, "new": 20, "explore": 10}
    assert result["deficits"] == {"core": 0, "new": 0, "explore": 0}


def test_explore_shortage_is_filled_with_core_not_foreign():
    candidates = (
        [cand(f"fav{i}", favorite=True) for i in range(5)]
        + [cand(f"fam{i}", familiar=True) for i in range(25)]
        + [cand(f"new{i}") for i in range(100)]
        + [cand(f"exp{i}", umbrellas=(POP,)) for i in range(2)]
    )

    result = mix.compose(candidates, 50, core_families={ROCK})

    assert len(result["tracks"]) == 50
    assert counts(result) == {"favorite": 3, "familiar": 18, "new": 27, "explore": 2}
    assert result["deficits"] == {"core": 0, "new": 0, "explore": 8}


def test_artist_cap_and_no_adjacent_artists():
    candidates = []
    for artist in ("A", "B", "C", "D", "E"):
        for i in range(4):
            candidates.append(cand(f"{artist}{i}", artist=artist))

    result = mix.compose(candidates, 10, core_families={ROCK})
    tracks = result["tracks"]

    assert len(tracks) == 10
    per_artist: dict[str, int] = {}
    for index, item in enumerate(tracks):
        per_artist[item["artist"]] = per_artist.get(item["artist"], 0) + 1
        if index:
            assert item["artist"] != tracks[index - 1]["artist"], "два подряд с артиста"
    assert max(per_artist.values()) <= 2


def test_deduplicates_by_id_and_track_key():
    candidates = [
        cand("1", artist="A", title="Song"),
        cand("1", artist="B", title="Other"),
        cand("2", artist="A", title="song"),
        cand("3", artist="A", title="Another"),
    ] + [cand(f"x{i}") for i in range(20)]

    result = mix.compose(candidates, 20, core_families={ROCK})
    ids = [item["id"] for item in result["tracks"]]
    keys = [(item["artist"].casefold(), item["title"].casefold()) for item in result["tracks"]]

    assert len(ids) == len(set(ids))
    assert len(keys) == len(set(keys))
    assert not ("2" in ids), "дубль по артисту+названию отброшен"


def test_empty_candidates_are_not_onboarding():
    result = mix.compose([], 50, core_families={ROCK})
    assert result["onboarding"] is False
    assert result["tracks"] == []
    assert result["deficits"]["core"] == 40
    assert result["deficits"]["new"] == 40
    assert result["deficits"]["explore"] == 10


def test_soften_shares_compresses_dominant_genre_and_lifts_small_ones():
    shares = mix.soften_shares(
        {
            "Rock & Alternative": 70.4,
            "Hip-Hop & R&B": 18.8,
            "Electronic": 7.0,
            "Pop": 3.9,
        }
    )
    assert abs(sum(shares.values()) - 1.0) < 1e-6
    assert shares["Rock & Alternative"] <= 0.501
    assert shares["Hip-Hop & R&B"] >= 0.22
    assert shares["Electronic"] >= 0.14
    assert shares["Pop"] == pytest.approx(0.05)
    assert list(shares) == sorted(shares, key=lambda name: -shares[name])


def test_family_quotas_use_largest_remainders_and_sum_to_total():
    quotas = mix.family_quotas({"A": 0.5, "B": 0.28, "C": 0.17, "D": 0.05}, 37)
    assert sum(quotas.values()) == 37
    assert quotas == {"A": 19, "B": 10, "C": 6, "D": 2} or quotas == {
        "A": 19, "B": 10, "C": 7, "D": 1
    }
    assert set(mix.family_quotas({"A": 0.6, "B": 0.4}, 10)) == {"A", "B"}
    assert sum(mix.family_quotas({"A": 0.6, "B": 0.4}, 10).values()) == 10


def test_family_shares_give_each_genre_its_quota():
    fams = [
        ("Rock & Alternative", 40),
        ("Hip-Hop & R&B", 40),
        ("Electronic", 40),
        ("Pop", 40),
    ]
    candidates = []
    for name, size in fams:
        candidates += [cand(f"{name}-{i}", umbrellas=(name,)) for i in range(size)]
    candidates += [cand(f"exp-{i}", umbrellas=("Jazz & Classical",)) for i in range(20)]
    result = mix.compose(
        candidates,
        50,
        core_families=[name for name, _ in fams],
        family_shares={
            "Rock & Alternative": 0.5,
            "Hip-Hop & R&B": 0.28,
            "Electronic": 0.17,
            "Pop": 0.05,
        },
    )
    assert len(result["tracks"]) == 50
    core_counts = {name: 0 for name, _ in fams}
    for item in result["tracks"]:
        for name in item["umbrellas"]:
            if name in core_counts:
                core_counts[name] += 1
    # Избранных кандидатов нет → все 40 мест ядра: 20/11/7/2 (наибольшие остатки).
    assert core_counts == {
        "Rock & Alternative": 20,
        "Hip-Hop & R&B": 11,
        "Electronic": 7,
        "Pop": 2,
    }
    assert sum(1 for item in result["tracks"] if "Jazz & Classical" in item["umbrellas"]) == 10


def test_recent_artist_is_demoted_behind_fresh_artists():
    candidates = [
        cand(f"recent-{i}", artist="Recent", umbrellas=(ROCK,), score=100.0)
        for i in range(2)
    ] + [
        cand(f"fresh-{i}", artist=f"Fresh {i}", umbrellas=(ROCK,), score=0.0)
        for i in range(20)
    ]
    for item in candidates[:2]:
        item["_recent_artist"] = True
    result = mix.compose(candidates, 10, core_families={ROCK})
    ids = [item["id"] for item in result["tracks"]]
    assert all(not track_id.startswith("recent-") for track_id in ids)


def test_favorites_take_one_track_per_artist_first():
    candidates = [
        cand("a1", artist="A", favorite=True, umbrellas=(ROCK,)),
        cand("a2", artist="A", favorite=True, umbrellas=(ROCK,)),
        cand("b1", artist="B", favorite=True, umbrellas=(ROCK,)),
        cand("c1", artist="C", favorite=True, umbrellas=(ROCK,)),
        cand("d1", artist="D", favorite=True, umbrellas=(ROCK,)),
    ] + [cand(f"new-{i}", umbrellas=(ROCK,)) for i in range(20)]
    result = mix.compose(candidates, 50, core_families={ROCK})
    favorite_artists = [item["artist"] for item in result["tracks"] if item["favorite"]]
    assert len(favorite_artists) == 3
    assert len(set(favorite_artists)) == 3, "избранное — по одному треку с артиста"
