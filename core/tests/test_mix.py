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
