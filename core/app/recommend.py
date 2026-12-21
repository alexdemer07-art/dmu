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
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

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
    tags_by_track: Mapping[str, Iterable[str]] | None = None,
    half_life_days: float = HALF_LIFE_DAYS,
) -> dict:
    """Действия → вес артистов и вес меток.

    `actions` — словари `{"artist_id", "kind", "age_days"}`, могут нести
    `track_id`. Порядок не важен: внутри сортируем по свежести, чтобы убывание
    повторов не зависело от того, как их отдал SQL.

    `tags_by_artist` — метки жанров артиста. Если для действия передан
    `tags_by_track[track_id]` (per-track жанры), вес действия раскладывается по
    ним; иначе — по меткам артиста. Артист без меток всё равно получает вес, но
    меткам ничего не отдаёт.
    """
    tags_by_artist = tags_by_artist or {}
    tags_by_track = tags_by_track or {}

    known: list[tuple[str, str, str, float]] = []
    for action in actions:
        artist = str(action.get("artist_id") or "")
        kind = action.get("kind")
        if not artist or kind not in WEIGHTS:
            continue
        track_id = str(action.get("track_id") or "")
        known.append((artist, track_id, kind, float(action.get("age_days") or 0.0)))

    # Свежие первыми: полный вес получает то, что было недавно.
    known.sort(key=lambda item: item[3])

    artists: dict[str, float] = {}
    repeats: dict[str, int] = {}
    tags: dict[str, float] = {}
    for artist, track_id, kind, age_days in known:
        value = WEIGHTS[kind] * decay(age_days, half_life_days)
        if kind in POSITIVE:
            repeats[artist] = repeats.get(artist, 0) + 1
            value /= math.sqrt(repeats[artist])
        artists[artist] = artists.get(artist, 0.0) + value

        names = list(tags_by_track.get(track_id) or ())
        if not names:
            names = list(tags_by_artist.get(artist) or ())
        if not names:
            continue
        share = value / len(names)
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

    # Сильнейший кандидат задаёт первый слот: волна должна открываться лучшим
    # треком, а не тем, что случайно выпало из шаблона 40/60. Доли при этом не
    # меняются — двигаем один элемент, а не всю раскладку.
    best = None
    best_familiar = None
    for flag in (True, False):
        if pools[flag]:
            candidate = pools[flag][0]
            if best is None or _sort_key(candidate) < _sort_key(best):
                best, best_familiar = candidate, flag

    slots = _slots(limit, familiar_target)
    if best is not None and slots and slots[0] != best_familiar and best_familiar in slots:
        slots.remove(best_familiar)
        slots.insert(0, best_familiar)

    state = {"counts": {}, "last": None, "max_per_artist": max_per_artist}
    out: list[dict] = []
    last_tags: set[str] = set()

    for want_familiar in slots:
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


# --- живая сессия ----------------------------------------------------------


SESSION_HOURS = 4
SWITCH_AFTER_SKIPS = 3

# Насколько событие двигает вкус внутри сессии. Числа маленькие намеренно:
# сессия — это «настроение вечера», а не переписывание вкуса.
BOOST = {"artist": 0.3, "tag": 0.15}
PENALTY = {
    "skip": {"artist": -0.4, "tag": -0.2},
    "half": {"artist": -0.1, "tag": -0.05},
    "dislike": {"artist": -1.0, "tag": -0.5},
}


def new_session(now: datetime | None = None) -> dict:
    stamp = _iso(now)
    return {
        "anchor": None,
        "boosts": {},
        "penalties": {},
        "skips": [],
        "artist_skips": {},
        "banned": [],
        "streak": 0,
        "started_at": stamp,
        "updated_at": stamp,
    }


def _iso(moment: datetime | None = None) -> str:
    moment = moment or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse(stamp: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def is_fresh(state: Mapping, now: datetime | None = None) -> bool:
    """Сессия живёт `SESSION_HOURS` от первого трека, а не от последнего.

    Иначе бесконечное радио продлевало бы вечер до утра, и «сегодняшнее
    настроение» превращалось бы в постоянную привычку.
    """
    started = _parse(state.get("started_at"))
    if started is None:
        return False
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (moment - started) <= timedelta(hours=SESSION_HOURS)


def _shift(
    state: dict,
    bucket: str,
    artist: str,
    tags: Iterable[str],
    artist_amount: float,
    tag_amount: float,
) -> None:
    """Артисту — своя поправка, меткам — своя, поровну между метками."""
    target = state[bucket]
    if artist:
        key = f"artist:{artist}"
        target[key] = round(target.get(key, 0.0) + artist_amount, 4)
    names = list(tags or ())
    if names:
        each = tag_amount / len(names)
        for name in names:
            key = f"tag:{name}"
            target[key] = round(target.get(key, 0.0) + each, 4)


def apply_event(
    state: Mapping,
    event: Mapping,
    now: datetime | None = None,
) -> tuple[dict, bool]:
    """Состояние сессии + событие → новое состояние и «пора сменить курс».

    Якорь двигает только то, что сработало: дослушанное до конца или лайкнутое.
    Скип якорем не становится никогда — иначе волна замкнулась бы на том, что
    человек только что выключил.
    """
    moment = now or datetime.now(timezone.utc)
    fresh = dict(state) if is_fresh(state, moment) else new_session(moment)
    fresh["boosts"] = dict(fresh.get("boosts") or {})
    fresh["penalties"] = dict(fresh.get("penalties") or {})
    fresh["artist_skips"] = dict(fresh.get("artist_skips") or {})
    fresh["skips"] = list(fresh.get("skips") or [])
    fresh["banned"] = list(fresh.get("banned") or [])
    fresh["updated_at"] = _iso(moment)

    kind = str(event.get("kind") or "")
    track = str(event.get("track_id") or "")
    artist = str(event.get("artist_id") or "")
    tags = [str(tag) for tag in (event.get("tags") or ())]
    switched = False

    if kind in ("full", "like"):
        if track:
            fresh["anchor"] = track
        _shift(fresh, "boosts", artist, tags, BOOST["artist"], BOOST["tag"])
        fresh["streak"] = 0
    elif kind in PENALTY:
        _shift(
            fresh,
            "penalties",
            artist,
            tags,
            PENALTY[kind]["artist"],
            PENALTY[kind]["tag"],
        )
        if track and track not in fresh["skips"]:
            fresh["skips"].append(track)
        if kind == "skip":
            fresh["streak"] = int(fresh.get("streak") or 0) + 1
            if artist:
                count = fresh["artist_skips"].get(artist, 0) + 1
                fresh["artist_skips"][artist] = count
                if count >= 2 and artist not in fresh["banned"]:
                    fresh["banned"].append(artist)
            if fresh["streak"] >= SWITCH_AFTER_SKIPS:
                switched = True
                fresh["streak"] = 0

    return fresh, switched


def adjustment(
    state: Mapping | None,
    artist: str,
    tags: Iterable[str] = (),
    now: datetime | None = None,
) -> float:
    """Поправка кандидата за сегодняшний вечер: плюсы сработавшего минус штрафы."""
    if not state or not is_fresh(state, now):
        return 0.0
    if artist and artist in (state.get("banned") or ()):
        return -2.0
    total = 0.0
    boosts = state.get("boosts") or {}
    penalties = state.get("penalties") or {}
    keys = [f"artist:{artist}"] if artist else []
    keys += [f"tag:{tag}" for tag in tags or ()]
    for key in keys:
        total += float(boosts.get(key, 0.0)) + float(penalties.get(key, 0.0))
    return total


__all__ = [
    "BOOST",
    "DEFAULT_FAMILIAR_RATIO",
    "DEFAULT_PER_ARTIST",
    "HALF_LIFE_DAYS",
    "PENALTY",
    "POSITIVE",
    "SESSION_HOURS",
    "SWITCH_AFTER_SKIPS",
    "WEIGHTS",
    "adjustment",
    "apply_event",
    "decay",
    "is_fresh",
    "new_session",
    "order_wave",
    "profile",
    "score_candidates",
]
