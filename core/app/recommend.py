"""Вкус и порядок волны — чистые функции.

Здесь нет ни HTTP, ни базы, ни часов: всё приходит аргументами, время — в виде
возраста действия в днях. Поэтому весь подбор проверяется в тестах целиком, без
подмены сети, а `wave.py` остаётся сборщиком кандидатов.

Смысл весов — как в разборе: дослушать важнее, чем лайкнуть, потому что лайк
ставится редко, а слушаем мы каждый день. Скип — минус, дизлайк — сильный минус
и (отдельно, в `wave.py`) постоянный запрет.
"""

from __future__ import annotations

import math
from typing import Iterable, Mapping

# Вес одного действия. Ступени прослушивания: «до конца» сильнее «половины»,
# но обе сильнее лайка — иначе редкие лайки перевешивают ежедневное слушание.
WEIGHTS: dict[str, float] = {
    "full": 2.0,
    "half": 1.5,
    "like": 1.0,
    "skip": -1.0,
    "dislike": -5.0,
}

# Положительные действия слабеют от повтора: десятое прослушивание артиста
# добавляет меньше первого. Отрицательные — нет: скип не «накапливается», он
# либо есть, либо нет.
POSITIVE = frozenset({"full", "half", "like"})

# Вкус стареет: действие двухмесячной давности весит вдвое меньше свежего.
HALF_LIFE_DAYS = 60.0


def decay(age_days: float, half_life_days: float = HALF_LIFE_DAYS) -> float:
    """Во сколько раз слабеет действие указанного возраста.

    Отрицательный возраст (часы разошлись) считаем свежим, а не усиливаем:
    «из будущего» — это сдвиг часов, а не любовь.
    """
    if half_life_days <= 0:
        raise ValueError("half_life_days must be positive")
    return 0.5 ** (max(0.0, float(age_days)) / float(half_life_days))


def profile(
    actions: Iterable[Mapping],
    tags_by_artist: Mapping[str, Iterable[str]] | None = None,
    *,
    half_life_days: float = HALF_LIFE_DAYS,
) -> dict:
    """Действия → вес артистов и вес меток.

    `actions` — словари `{"artist_id", "kind", "age_days"}`. Порядок не важен:
    внутри сортируем по свежести, чтобы убывание повторов не зависело от того,
    как их отдал SQL.

    `tags_by_artist` — метки жанров. Артист без меток всё равно получает вес, но
    меткам ничего не отдаёт: так нишевый андеграунд участвует в подборе, не
    притворяясь, что мы знаем его жанр.
    """
    tags_by_artist = tags_by_artist or {}

    known: list[tuple[str, str, float]] = []
    for action in actions:
        artist = str(action.get("artist_id") or "")
        kind = action.get("kind")
        if not artist or kind not in WEIGHTS:
            continue
        known.append((artist, kind, float(action.get("age_days") or 0.0)))

    # Свежие первыми: полный вес получает то, что было недавно.
    known.sort(key=lambda item: item[2])

    artists: dict[str, float] = {}
    repeats: dict[str, int] = {}
    for artist, kind, age_days in known:
        value = WEIGHTS[kind] * decay(age_days, half_life_days)
        if kind in POSITIVE:
            repeats[artist] = repeats.get(artist, 0) + 1
            value /= math.sqrt(repeats[artist])
        artists[artist] = artists.get(artist, 0.0) + value

    tags: dict[str, float] = {}
    for artist, weight in artists.items():
        names = list(tags_by_artist.get(artist) or ())
        if not names:
            continue
        share = weight / len(names)
        for name in names:
            tags[name] = tags.get(name, 0.0) + share

    return {"artists": artists, "tags": tags}


# --- оценка и порядок ------------------------------------------------------


DEFAULT_FAMILIAR_RATIO = 0.4
DEFAULT_PER_ARTIST = 2


def _sort_key(candidate: Mapping) -> tuple:
    """Детерминированный порядок: сильный первым, при равенстве — по id.

    Без второго ключа одинаковые оценки давали бы разный список при каждом
    запуске, и тест не смог бы отличить порядок от везения.
    """
    return (-float(candidate.get("score") or 0.0), str(candidate.get("id") or ""))


def _artist_key(candidate: Mapping) -> str:
    return str(candidate.get("artist_id") or candidate.get("artist") or "")


def score_candidates(
    candidates: Iterable[Mapping],
    taste: Mapping,
    tags_by_artist: Mapping[str, Iterable[str]] | None = None,
    *,
    familiar_artists: Iterable[str] = (),
    artist_weight: float = 1.0,
    tag_weight: float = 0.6,
) -> list[dict]:
    """Кандидаты → те же кандидаты с оценкой и признаком «знакомое».

    Вкус и метки живут в разных масштабах (вес артиста — единицы, вес метки —
    десятки), поэтому оба делятся на свой максимум: оценка складывается из
    сопоставимых чисел, а не из «что больше, то и главнее».

    `familiar_artists` — артисты, которых человек уже знает (лайк или давнее
    прослушивание). Это не «нравится», это «знакомо»: в волне нужен баланс.
    """
    tags_by_artist = tags_by_artist or {}
    familiar = set(familiar_artists)

    artist_taste = taste.get("artists") or {}
    tag_taste = taste.get("tags") or {}
    artist_scale = max([abs(float(v)) for v in artist_taste.values()] + [1.0])
    tag_scale = max([abs(float(v)) for v in tag_taste.values()] + [1.0])

    scored: list[dict] = []
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        key = _artist_key(candidate)
        names = [str(name) for name in (tags_by_artist.get(key) or ())]
        artist_score = float(artist_taste.get(key, 0.0)) / artist_scale
        tag_score = (
            sum(float(tag_taste.get(name, 0.0)) for name in names) / len(names) / tag_scale
            if names
            else 0.0
        )
        item = dict(candidate)
        item["artist_key"] = key
        item["tags"] = names
        item["familiar"] = key in familiar
        item["score"] = artist_weight * artist_score + tag_weight * tag_score
        scored.append(item)

    scored.sort(key=_sort_key)
    return scored


def _slots(limit: int, familiar_target: int) -> list[bool]:
    """Раскладывает «знакомое» по списку ровно, а не пачкой в начале.

    Bresenham: доля знакомах на любой приставке не уезжает от целевой, поэтому
    первые десять треков тоже дают около 40%, а не «пять знакомых, потом всё
    новое».
    """
    familiar_target = max(0, min(familiar_target, limit))
    if familiar_target == 0:
        return [False] * limit
    return [
        math.floor((index + 1) * familiar_target / limit)
        > math.floor(index * familiar_target / limit)
        for index in range(limit)
    ]


def _pick(pool, state, *, want_tags: set[str], lookahead: int):
    """Первый подходящий трек из пула: без повтора артиста и без перебора.

    Среди первых `lookahead` подходящих предпочитаем тот, что делит метку с
    предыдущим треком: так волна не прыгает с металла на эмбиент. Если общих
    меток нет — берём самый сильный.
    """
    first_valid = None
    for candidate in pool[:lookahead]:
        if candidate.get("_used"):
            continue
        key = candidate["artist_key"]
        if state["counts"].get(key, 0) >= state["max_per_artist"]:
            continue
        if key == state["last"]:
            continue
        if first_valid is None:
            first_valid = candidate
        if want_tags and set(candidate.get("tags") or ()) & want_tags:
            return candidate
    return first_valid


def _pick_any(pool, state):
    """Аварийный запас: соседство нарушаем, лишь бы волна не оборвалась."""
    for candidate in pool:
        if candidate.get("_used"):
            continue
        key = candidate["artist_key"]
        if state["counts"].get(key, 0) >= state["max_per_artist"]:
            continue
        return candidate
    return None


def order_wave(
    scored: Iterable[Mapping],
    limit: int,
    *,
    familiar_ratio: float = DEFAULT_FAMILIAR_RATIO,
    max_per_artist: int = DEFAULT_PER_ARTIST,
    lookahead: int = 5,
) -> list[dict]:
    """Оценённые кандидаты → готовый порядок волны.

    Три правила, и все про разнообразие: доля знакомого, не больше
    `max_per_artist` треков с артиста и никаких двух подряд от одного.
    Если чего-то не хватает — добираем из другого пула, а не обрываем список.
    """
    limit = max(0, int(limit))
    if limit == 0:
        return []

    max_per_artist = max(1, int(max_per_artist))
    familiar_target = round(limit * max(0.0, min(1.0, float(familiar_ratio))))

    # Материализуем один раз: на входе бывает генератор, а фильтруем дважды.
    given = [c for c in scored if isinstance(c, Mapping)]

    def prepare(items):
        ready = [dict(c) for c in items]
        for item in ready:
            item.setdefault("artist_key", _artist_key(item))
            item.setdefault("tags", [])
            item.setdefault("score", 0.0)
        ready.sort(key=_sort_key)
        return ready

    pools = {
        True: prepare(c for c in given if c.get("familiar")),
        False: prepare(c for c in given if not c.get("familiar")),
    }

    state = {"counts": {}, "last": None, "max_per_artist": max_per_artist}
    out: list[dict] = []
    last_tags: set[str] = set()

    for want_familiar in _slots(limit, familiar_target):
        candidate = _pick(pools[want_familiar], state, want_tags=last_tags, lookahead=lookahead)
        if candidate is None:
            candidate = _pick(pools[not want_familiar], state, want_tags=last_tags, lookahead=lookahead)
        if candidate is None:
            candidate = _pick_any(pools[want_familiar] + pools[not want_familiar], state)
        if candidate is None:
            break

        candidate["_used"] = True
        key = candidate["artist_key"]
        state["counts"][key] = state["counts"].get(key, 0) + 1
        state["last"] = key
        last_tags = set(candidate.get("tags") or ())
        clean = {name: value for name, value in candidate.items() if name != "_used"}
        out.append(clean)

    return out


__all__ = [
    "DEFAULT_FAMILIAR_RATIO",
    "DEFAULT_PER_ARTIST",
    "HALF_LIFE_DAYS",
    "POSITIVE",
    "WEIGHTS",
    "decay",
    "order_wave",
    "profile",
    "score_candidates",
]
