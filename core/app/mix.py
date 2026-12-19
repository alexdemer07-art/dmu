"""Чистый планировщик состава волны: квоты, разнообразие и порядок.

Здесь нет ни HTTP, ни базы, ни времени. На вход приходят уже оценённые и
аннотированные кандидаты (зонтики жанров, знакомый ли артист, избранное ли),
на выход — упорядоченный список и дефициты, по которым оркестратор (`wave.py`)
понимает, что пул кандидатов надо расширить.

Квоты (для `limit=50`): ядро 40 и исследование 10; из ядра ~5% избранного
(3 трека), среди остальных 37 — знакомые не больше 18 и новые не меньше 19.
Для `limit=30`: ядро 24, исследование 6, избранное 2, знакомые ≤11.

Жёсткие правила: чужими жанрами ядро не добивается (исследование ≤20%),
знакомыми не добивается больше половины ядра, артист — не больше двух
треков и не два подряд. Если «новых» не хватило, список не укорачивается
молча: возвращается дефицит `new`/`core`, и `wave.py` идёт за новыми
кандидатами. Если знакомые кончились — остаток ядра добивается только
новыми.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

CORE_SHARE = 0.8
EXPLORE_SHARE = 0.2
FAVORITE_SHARE = 0.05
FAMILIAR_SHARE = 0.5
MAX_PER_ARTIST = 2
CORE_COVERAGE = 0.8


def core_umbrellas(
    weights: Mapping[str, float],
    *,
    coverage: float = CORE_COVERAGE,
) -> list[str]:
    """Зонтики ядра: самые весомые жанры, покрывающие `coverage` веса.

    Отрицательные и нулевые веса — не вкус, а шум/минус; их не берём. Если
    положительных весов нет вовсе, список пуст — это сигнал для чарт-
    онбординга. При равных весах порядок детерминированный (по имени).
    """
    positive = [
        (str(name), float(weight))
        for name, weight in weights.items()
        if float(weight or 0.0) > 0.0
    ]
    if not positive:
        return []
    positive.sort(key=lambda pair: (-pair[1], pair[0]))
    total = sum(weight for _, weight in positive)
    target = total * max(0.0, min(1.0, float(coverage)))
    selected: list[str] = []
    running = 0.0
    for name, weight in positive:
        selected.append(name)
        running += weight
        if running >= target - 1e-9:
            break
    return selected


def quotas(limit: int) -> dict[str, int]:
    """Целевые размеры корзин для `limit` треков."""
    limit = max(0, int(limit))
    explore = int(limit * EXPLORE_SHARE)  # для 50/30/20 это ровно 10/6/4
    core = limit - explore
    favorite = int(limit * FAVORITE_SHARE + 0.5)
    favorite = min(favorite, core)
    regular = core - favorite
    familiar_cap = int(regular * FAMILIAR_SHARE)
    new_min = regular - familiar_cap
    return {
        "limit": limit,
        "core": core,
        "explore": explore,
        "favorite": favorite,
        "new": new_min,
    }


def _norm(text: Any) -> str:
    return " ".join(str(text or "").casefold().split())


def _track_key(item: Mapping) -> tuple[str, str]:
    return _norm(item.get("artist") or item.get("artist_id")), _norm(item.get("title"))


def _artist_key(item: Mapping) -> str:
    return str(item.get("artist_id") or item.get("artist") or "")


def _sort_items(pool: Sequence[tuple[int, dict]]) -> list[dict]:
    """Внутри корзины сильнее по оценке, при равенстве — исходный порядок."""
    return [
        item
        for _, item in sorted(
            pool,
            key=lambda pair: (-float(pair[1].get("score") or 0.0), pair[0]),
        )
    ]


def _dedupe(candidates: Iterable[Any]) -> list[dict]:
    seen_ids: set[str] = set()
    seen_keys: set[tuple[str, str]] = set()
    out: list[dict] = []
    for item in candidates:
        if not isinstance(item, Mapping):
            continue
        track_id = str(item.get("id") or "")
        key = _track_key(item)
        artist = _artist_key(item)
        if not track_id or not artist or not key[1]:
            continue
        if track_id in seen_ids or key in seen_keys:
            continue
        seen_ids.add(track_id)
        seen_keys.add(key)
        out.append(dict(item))
    return out


def _select(
    pool: Sequence[dict],
    want: int,
    counts: dict[str, int],
    used: set[str],
    *,
    max_per_artist: int,
) -> list[dict]:
    selected: list[dict] = []
    if want <= 0:
        return selected
    for item in pool:
        if len(selected) >= want:
            break
        track_id = str(item.get("id") or "")
        if track_id in used:
            continue
        artist = _artist_key(item)
        if counts.get(artist, 0) >= max_per_artist:
            continue
        counts[artist] = counts.get(artist, 0) + 1
        used.add(track_id)
        selected.append(item)
    return selected


def _spread_positions(total: int, count: int) -> list[int]:
    """`count` равномерно распределённых позиций среди `total` (0..total-1)."""
    if count <= 0 or total <= 0:
        return []
    count = min(count, total)
    return [int((index + 0.5) * total / count) for index in range(count)]


def _slots(
    total: int,
    familiar: int,
    new: int,
    favorite: int,
    explore: int,
) -> list[str]:
    """Последовательность корзин: избранное и исследование идут вкраплениями."""
    labels: list[str | None] = [None] * total
    explore_positions = set(_spread_positions(total, explore))
    rest = [index for index in range(total) if index not in explore_positions]
    favorite_positions = {
        rest[index] for index in _spread_positions(len(rest), favorite)
    }
    rest = [index for index in rest if index not in favorite_positions]
    # «Новые» распределяем равномерно среди остатка; знакомые занимают
    # оставшиеся места — так они чередуются, а не идут блоком.
    new_positions = {
        rest[index] for index in _spread_positions(len(rest), new)
    }
    for index in explore_positions:
        labels[index] = "explore"
    for index in favorite_positions:
        labels[index] = "favorite"
    for index in rest:
        labels[index] = "new" if index in new_positions else "familiar"
    return [label for label in labels if label is not None]


def _pop_eligible(
    items: list[dict],
    last_artist: str | None,
    remaining: dict[str, int],
) -> dict | None:
    """Берёт трек не того же артиста, начиная с самого частого в остатке.

    Жадность «первый попавшийся» может оставить в конце два трека одного
    артиста подряд; выбор артиста с наибольшим остатком этого избегает.
    """
    best_index: int | None = None
    best_left = -1
    for index, item in enumerate(items):
        artist = _artist_key(item)
        if artist == last_artist:
            continue
        left = remaining.get(artist, 0)
        if left > best_left:
            best_left = left
            best_index = index
    if best_index is None:
        return None
    picked = items.pop(best_index)
    artist = _artist_key(picked)
    remaining[artist] = max(0, remaining.get(artist, 0) - 1)
    return picked


def compose(
    candidates: Iterable[Any],
    limit: int,
    *,
    core_families: Iterable[str] = (),
) -> dict:
    """Кандидаты → `{"tracks": [...], "deficits": {...}, "onboarding": bool}`.

    Кандидат — словарь с `id`, `artist`/`artist_id`, `title`, `score`,
    `umbrellas` (список зонтиков), `familiar` (знакомый артист) и `favorite`
    (давно не игранное избранное). `core_families` — зонтики ядра.
    """
    limit = max(0, int(limit))
    families = {str(name) for name in core_families if str(name)}
    if not families:
        return {
            "tracks": [],
            "deficits": {"core": 0, "new": 0, "explore": 0},
            "onboarding": True,
        }

    targets = quotas(limit)
    pools: dict[str, list[tuple[int, dict]]] = {
        "favorite": [],
        "familiar": [],
        "new": [],
        "explore": [],
    }
    for index, item in enumerate(_dedupe(candidates)):
        if item.get("favorite"):
            pools["favorite"].append((index, item))
            continue
        umbrellas = {str(name) for name in (item.get("umbrellas") or ())}
        is_familiar = bool(item.get("familiar"))
        if is_familiar or (umbrellas & families):
            pools["familiar" if is_familiar else "new"].append((index, item))
        else:
            pools["explore"].append((index, item))

    ordered = {name: _sort_items(pool) for name, pool in pools.items()}
    counts: dict[str, int] = {}
    used: set[str] = set()

    favorites = _select(
        ordered["favorite"],
        targets["favorite"],
        counts,
        used,
        max_per_artist=MAX_PER_ARTIST,
    )
    regular_target = max(0, targets["core"] - len(favorites))
    familiar_cap = int(regular_target * FAMILIAR_SHARE)
    familiar = _select(
        ordered["familiar"],
        familiar_cap,
        counts,
        used,
        max_per_artist=MAX_PER_ARTIST,
    )
    new_needed = max(0, regular_target - len(familiar))
    new_core = _select(
        ordered["new"],
        new_needed,
        counts,
        used,
        max_per_artist=MAX_PER_ARTIST,
    )
    core_deficit = max(
        0,
        targets["core"] - len(favorites) - len(familiar) - len(new_core),
    )
    new_deficit = max(0, new_needed - len(new_core))

    explore = _select(
        ordered["explore"],
        targets["explore"],
        counts,
        used,
        max_per_artist=MAX_PER_ARTIST,
    )
    explore_deficit = max(0, targets["explore"] - len(explore))
    # Если пул исследования оказался меньше квоты, недостающие места можно
    # занять только своими же новыми треками (чужими — никогда): так волна
    # не укорачивается и не превышает потолок 20% на чужие жанры.
    new_all = list(new_core)
    if explore_deficit:
        new_all.extend(
            _select(
                ordered["new"],
                explore_deficit,
                counts,
                used,
                max_per_artist=MAX_PER_ARTIST,
            )
        )

    total = len(favorites) + len(familiar) + len(new_all) + len(explore)
    labels = _slots(
        total,
        len(familiar),
        len(new_all),
        len(favorites),
        len(explore),
    )
    buckets: dict[str, list[dict]] = {
        "favorite": favorites,
        "familiar": familiar,
        "new": new_all,
        "explore": explore,
    }
    order = ["favorite", "familiar", "new", "explore"]
    remaining: dict[str, int] = {}
    for items in buckets.values():
        for item in items:
            artist = _artist_key(item)
            remaining[artist] = remaining.get(artist, 0) + 1
    tracks: list[dict] = []
    last_artist: str | None = None
    for label in labels:
        picked = _pop_eligible(buckets[label], last_artist, remaining)
        if picked is None:
            for other in order:
                if other == label or not buckets[other]:
                    continue
                picked = _pop_eligible(buckets[other], last_artist, remaining)
                if picked is not None:
                    break
        if picked is None:
            # Остались только треки последнего артиста: лучше честно
            # остановиться, чем поставить два подряд.
            break
        tracks.append(picked)
        last_artist = _artist_key(picked)

    return {
        "tracks": tracks,
        "deficits": {
            "core": core_deficit,
            "new": new_deficit,
            "explore": explore_deficit,
        },
        "onboarding": False,
    }


__all__ = [
    "CORE_COVERAGE",
    "CORE_SHARE",
    "EXPLORE_SHARE",
    "FAVORITE_SHARE",
    "FAMILIAR_SHARE",
    "MAX_PER_ARTIST",
    "compose",
    "core_umbrellas",
    "quotas",
]
