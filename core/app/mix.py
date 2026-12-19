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

import math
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


def soften_shares(
    weights: Mapping[str, float],
    *,
    exponent: float = 0.5,
    min_share: float = 0.05,
    max_share: float = 0.5,
) -> dict[str, float]:
    """Веса жанров → смягчённые доли для ленты (сумма 1).

    Доминирующий жанр опускаем (потолок 50%), маленькие поднимаем (пол 5%),
    середину сжимаем корнем из веса: 70/19/7/4% → ~50/28/17/5%.
    Только положительные веса; порядок — по убыванию доли.
    """
    positive = {
        str(name): float(weight)
        for name, weight in (weights or {}).items()
        if float(weight or 0.0) > 0.0
    }
    if not positive:
        return {}
    if len(positive) == 1:
        return {next(iter(positive)): 1.0}
    total = sum(positive.values())
    floor = min(min_share, 1.0 / len(positive))
    raw_share = {name: value / total for name, value in positive.items()}
    shares: dict[str, float] = {}
    small = [name for name, share in raw_share.items() if share < floor]
    for name in small:
        shares[name] = floor
    budget = 1.0 - floor * len(small)
    remaining = [name for name in positive if name not in small]
    # Потолок: если кто-то выше max_share — фиксируем и перераспределяем остаток.
    while remaining and budget > 1e-9:
        powered = {name: positive[name] ** exponent for name in remaining}
        powered_total = sum(powered.values()) or 1.0
        capped = []
        for name in list(remaining):
            value = budget * powered[name] / powered_total
            if value > max_share:
                shares[name] = max_share
                budget = max(0.0, budget - max_share)
                capped.append(name)
                remaining.remove(name)
        if not capped:
            for name in remaining:
                shares[name] = budget * powered[name] / powered_total
            budget = 0.0
            remaining = []
    for name in remaining:
        shares.setdefault(name, 0.0)
    return dict(sorted(shares.items(), key=lambda pair: (-pair[1], pair[0])))


def family_quotas(shares: Mapping[str, float], total: int) -> dict[str, int]:
    """Целые квоты на `total` мест методом наибольших остатков."""
    total = max(0, int(total))
    clean = {str(name): max(0.0, float(value)) for name, value in (shares or {}).items()}
    clean = {name: value for name, value in clean.items() if value > 0}
    if total <= 0 or not clean:
        return {}
    share_sum = sum(clean.values()) or 1.0
    exact = {name: clean[name] / share_sum * total for name in clean}
    quotas_out = {name: int(math.floor(value)) for name, value in exact.items()}
    remainder = total - sum(quotas_out.values())
    order = sorted(
        clean,
        key=lambda name: (-(exact[name] - quotas_out[name]), -clean[name], name),
    )
    for name in order[:remainder]:
        quotas_out[name] += 1
    return quotas_out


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
    """Внутри корзины сильнее по оценке; недавно игравшие артисты — в конец.

    Избранное сортируется не по весу, а по честной очереди (`_favorite_rank`):
    сначала артисты, которые ещё не играли/играли давнее, потом остальные.
    """
    def key(pair):
        index, item = pair
        recent = 1 if item.get("_recent_artist") else 0
        if item.get("favorite"):
            return (recent, 0, int(item.get("_favorite_rank", index)), index)
        return (
            recent,
            1,
            -float(item.get("score") or 0.0),
            index,
        )

    return [item for _, item in sorted(pool, key=key)]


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


def _select_favorites(
    pool: Sequence[dict],
    want: int,
    counts: dict[str, int],
    used: set[str],
    *,
    max_per_artist: int,
) -> list[dict]:
    """Избранное: сначала по одному треку с разных артистов, потом добор."""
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
        if counts.get(artist, 0) >= 1:
            continue
        counts[artist] = counts.get(artist, 0) + 1
        used.add(track_id)
        selected.append(item)
    if len(selected) < want:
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


def _select_family(
    familiar_pool: Sequence[dict],
    new_pool: Sequence[dict],
    quota: int,
    familiar_target: int,
    counts: dict[str, int],
    used: set[str],
    *,
    max_per_artist: int,
) -> tuple[list[dict], list[dict]]:
    familiar = _select(
        familiar_pool,
        min(max(0, familiar_target), quota),
        counts,
        used,
        max_per_artist=max_per_artist,
    )
    new = _select(
        new_pool,
        max(0, quota - len(familiar)),
        counts,
        used,
        max_per_artist=max_per_artist,
    )
    return familiar, new


def compose(
    candidates: Iterable[Any],
    limit: int,
    *,
    core_families: Iterable[str] = (),
    family_shares: Mapping[str, float] | None = None,
) -> dict:
    """Кандидаты → `{"tracks": [...], "deficits": {...}, "onboarding": bool}`.

    Кандидат — словарь с `id`, `artist`/`artist_id`, `title`, `score`,
    `umbrellas` (список зонтиков), `familiar` (знакомый артист) и `favorite`
    (давно не игранное избранное). `core_families` — зонтики ядра.
    `family_shares` (если задан) — смягчённые доли жанров внутри ядра:
    каждая семья получает свою квоту, а не «кто громче, тот и прав».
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
    universal_familiar: list[tuple[int, dict]] = []
    for index, item in enumerate(_dedupe(candidates)):
        if item.get("favorite"):
            pools["favorite"].append((index, item))
            continue
        umbrellas = {str(name) for name in (item.get("umbrellas") or ())}
        is_familiar = bool(item.get("familiar"))
        if is_familiar or (umbrellas & families):
            pools["familiar" if is_familiar else "new"].append((index, item))
            if is_familiar and not (umbrellas & families):
                universal_familiar.append((index, item))
        else:
            pools["explore"].append((index, item))

    ordered = {name: _sort_items(pool) for name, pool in pools.items()}
    counts: dict[str, int] = {}
    used: set[str] = set()

    favorites = _select_favorites(
        ordered["favorite"],
        targets["favorite"],
        counts,
        used,
        max_per_artist=MAX_PER_ARTIST,
    )
    regular_target = max(0, targets["core"] - len(favorites))

    shares: dict[str, float] = {}
    if family_shares:
        for name, value in family_shares.items():
            if str(name) in families and float(value or 0.0) > 0:
                shares[str(name)] = float(value)
    if shares:
        # Сначала маленькие жанры — чтобы крупный не разобрал их общих артистов.
        quotas_by_family = family_quotas(shares, regular_target)
        familiar_cap = int(regular_target * FAMILIAR_SHARE)
        familiar_targets = family_quotas(
            {name: shares.get(name, 0.0) for name in quotas_by_family},
            familiar_cap,
        )
        familiar_selected: list[dict] = []
        new_selected: list[dict] = []
        family_order = sorted(
            quotas_by_family, key=lambda name: (quotas_by_family[name], name)
        )
        universal_sorted = _sort_items(universal_familiar)
        for family in family_order:
            quota = quotas_by_family[family]
            if quota <= 0:
                continue
            fam_familiar = [
                item
                for item in ordered["familiar"]
                if family in (item.get("umbrellas") or ())
            ] + universal_sorted
            fam_new = [
                item
                for item in ordered["new"]
                if family in (item.get("umbrellas") or ())
            ]
            fam_fam_picked, fam_new_picked = _select_family(
                fam_familiar,
                fam_new,
                quota,
                familiar_targets.get(family, 0),
                counts,
                used,
                max_per_artist=MAX_PER_ARTIST,
            )
            familiar_selected.extend(fam_fam_picked)
            new_selected.extend(fam_new_picked)
        core_deficit = max(
            0,
            regular_target - len(familiar_selected) - len(new_selected),
        )
        new_deficit = core_deficit
        familiar = familiar_selected
        new_core = new_selected
    else:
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
    "family_quotas",
    "quotas",
    "soften_shares",
]
