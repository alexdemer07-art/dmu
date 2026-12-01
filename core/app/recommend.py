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


__all__ = ["HALF_LIFE_DAYS", "POSITIVE", "WEIGHTS", "decay", "profile"]
