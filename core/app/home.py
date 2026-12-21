"""«Главная»: серверные полки — новинки любимых, жанры, чарты.

Клиент больше не собирает Главную сам из `getAlbumList2`: сервер знает
жанровый профиль, лайки и Deezer-данные, поэтому полки одинаковы на всех
устройствах одного пользователя (кэш ответа в `catalog_cache` — 6 часов).
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timezone
from pathlib import Path

from . import artist_prefs, catalog, mix, recommend, stations, track_genres, wave
from .charts import msk_now, read_chart
from .db import connect
from .genres import LEAF_TO_UMBRELLA, LEAVES, UMBRELLA_DEEZER_GENRES
from .tracks import resolve_track_id

log = logging.getLogger("dmu.home")

HOME_CACHE_TTL = 6 * 3600
# Списки альбомов артиста меняются медленно; 12 часов экономят запросы к Deezer.
ARTIST_ALBUMS_TTL = 12 * 3600
ARTIST_ALBUMS_LIMIT = 10
ALBUM_TRACKS_TTL = 12 * 3600
# Сколько любимых артистов проверяем в сети за одну сборку. У активного
# пользователя лайкнутых артистов сотни, и веер «по одному запросу на каждого»
# 2026-12-20 положил сервис: ~600 запросов к Deezer разом, 429-шторм и гигабайт
# памяти. В ответе на запрос в сеть идём только за свежими лайками; остальных
# догревает фоновый `liked_albums_loop`, а полки читают их из кэша.
NEW_RELEASES_ARTISTS_MAX = 40
# Фоновый догрев списков альбомов: один запрос в секунду, как у жанров.
LIKED_ALBUMS_FIRST_DELAY = 15.0
LIKED_ALBUMS_INTERVAL = 1.0
LIKED_ALBUMS_IDLE = 600.0
# Артист, на котором Deezer споткнулся, пропускается на 10 минут: иначе один
# битый id блокировал бы очередь остальных.
LIKED_ALBUMS_BACKOFF = 600.0
RELEASE_WINDOW_DAYS = 7
TRACKS_PER_RELEASE = 3
NEW_RELEASES_MAX = 50
GENRE_SHELF_MAX = 12
CHART_MAX = 30
DEFAULT_GENRES = ("Pop", "Hip-Hop & R&B", "Rock & Alternative", "Electronic")

# Станция «Музыка для работы» живёт в `stations.py`: тот же пул кормит полку и
# бесконечную волну (`/api/wave?station=work`). Имена ниже оставлены алиасами
# для тестов и обратной совместимости.
WORK_PLAYLIST_ID = stations.WORK_PLAYLIST_ID
WORK_PLAYLIST_LIMIT = stations.WORK_PLAYLIST_LIMIT
WORK_SEARCH_QUERY = stations.WORK_SEARCH_QUERY
WORK_SHELF_TITLE = stations.WORK_SHELF_TITLE
WORK_SHELF_MAX = stations.WORK_SHELF_MAX
WORK_SHELF_POOL = stations.WORK_SHELF_POOL
is_instrumental_track = stations.is_instrumental_track
rotate_work_pool = stations.rotate_work_pool

# Сборка Главной — одна на пользователя в момент времени: телефон и ПК,
# открывшие Главную разом, раньше запускали две параллельные сборки. Ключ —
# event loop: тесты создают свой на каждый тест.
_build_locks: dict[object, dict[str, asyncio.Lock]] = {}


def _build_lock(user_id: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _build_locks.setdefault(loop, {})
    lock = locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        locks[user_id] = lock
    return lock


# --- чистые функции --------------------------------------------------------


def release_age_days(release_date: str, today: date) -> int | None:
    """Возраст релиза в днях; битая/пустая дата — None."""
    try:
        parsed = date.fromisoformat(str(release_date or "")[:10])
    except ValueError:
        return None
    return (today - parsed).days


def is_fresh_release(release_date: str, today: date) -> bool:
    """Окно «новинок»: вышел 1-го — виден 1–7, 8-го (прошло 7 дней) уже нет."""
    age = release_age_days(release_date, today)
    return age is not None and 0 <= age < RELEASE_WINDOW_DAYS


def rotate_release_tracks(
    tracks: list[dict], days_since_release: int
) -> list[dict]:
    """3 трека релиза на сегодня с дневной ротацией по кругу.

    День релиза (age=0) — треки 0–2, следующий день — 3–5 и т.д.; если треков
    меньше трёх или они кончились — берём по кругу.
    """
    if not tracks:
        return []
    take = min(TRACKS_PER_RELEASE, len(tracks))
    start = (max(0, days_since_release) * TRACKS_PER_RELEASE) % len(tracks)
    return [tracks[(start + i) % len(tracks)] for i in range(take)]


def filter_home_tracks(
    tracks: list[dict],
    *,
    liked_keys: set,
    disliked: set[str],
    muted: set[str],
) -> list[dict]:
    """Убирает лайкнутое, дизлайки, заглушенных артистов и дубли по track_key."""
    seen = set()
    out: list[dict] = []
    for item in tracks:
        if not isinstance(item, dict):
            continue
        track_id = str(item.get("id") or "")
        if not track_id:
            continue
        if f"tr_{track_id}" in disliked:
            continue
        artist_id = str(item.get("artist_id") or "")
        if artist_id.startswith("ar_"):
            artist_id = artist_id[3:]
        if artist_id and artist_id in muted:
            continue
        key = wave.track_key(item)
        if not key[1] or key in liked_keys or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


# --- база ------------------------------------------------------------------


def liked_artist_ids(db_path: Path, user_id: str) -> list[str]:
    """Все артисты, у которых есть хотя бы один лайкнутый трек; новые лайки сверху."""
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT t.artist_id AS artist_id, MAX(l.created_at) AS last_like
              FROM likes l
              JOIN tracks t ON t.id = l.track_id
             WHERE l.user_id = ? AND t.artist_id IS NOT NULL
             GROUP BY t.artist_id
             ORDER BY last_like DESC, t.artist_id
            """,
            (user_id,),
        ).fetchall()
    ids: list[str] = []
    for row in rows:
        raw = str(row["artist_id"] or "")
        if raw.startswith("ar_"):
            raw = raw[3:]
        if raw.isdigit() and raw not in ids:
            ids.append(raw)
    return ids


# --- сеть ------------------------------------------------------------------


def _albums_cache_key(artist_id: str, limit: int = ARTIST_ALBUMS_LIMIT) -> str:
    return catalog._cache_key(f"/artist/{artist_id}/albums", {"limit": limit})


def _album_rows(payload: dict) -> list[dict]:
    rows = [
        item
        for item in payload.get("data") or []
        if isinstance(item, dict) and item.get("id") and item.get("release_date")
    ]
    rows.sort(key=lambda item: str(item.get("release_date")), reverse=True)
    return rows


def _cached_artist_albums(db_path: Path, artist_id: str) -> list[dict] | None:
    """Свежий список альбомов из кэша; протух или пуст — None (нужен запрос)."""
    payload = catalog.cache_get(
        db_path, _albums_cache_key(artist_id), ttl=ARTIST_ALBUMS_TTL
    )
    return _album_rows(payload) if isinstance(payload, dict) else None


async def _artist_albums(
    db_path: Path, artist_id: str, limit: int = ARTIST_ALBUMS_LIMIT
) -> list[dict]:
    payload = await catalog.deezer(
        f"/artist/{artist_id}/albums",
        {"limit": limit},
        db_path,
        ttl=ARTIST_ALBUMS_TTL,
    )
    return _album_rows(payload)


def _stale_album_artist(
    db_path: Path, *, skip: set[str] | frozenset[str] = frozenset()
) -> str | None:
    """Любимый артист (любого пользователя), чей список альбомов протух или пуст.

    Свежие лайки — первыми: если фоновый догрев не успел за всеми, к моменту
    открытия Главной обновлены самые нужные.
    """
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT t.artist_id AS artist_id
              FROM likes l
              JOIN tracks t ON t.id = l.track_id
             WHERE t.artist_id IS NOT NULL
             GROUP BY t.artist_id
             ORDER BY MAX(l.created_at) DESC, t.artist_id
            """
        ).fetchall()
        fresh = {
            row["key"]
            for row in conn.execute(
                "SELECT key FROM catalog_cache "
                "WHERE key LIKE '/artist/%/albums?%' AND fetched_at > datetime('now', ?)",
                (f"-{ARTIST_ALBUMS_TTL} seconds",),
            )
        }
    for row in rows:
        raw = str(row["artist_id"] or "")
        if raw.startswith("ar_"):
            raw = raw[3:]
        if raw.isdigit() and raw not in skip and _albums_cache_key(raw) not in fresh:
            return raw
    return None


async def refresh_liked_albums(
    db_path: Path, *, skip: set[str] | frozenset[str] = frozenset()
) -> int:
    """Один шаг фонового догрева: обновляет альбомы одного артиста."""
    artist_id = _stale_album_artist(db_path, skip=skip)
    if artist_id is None:
        return 0
    await _artist_albums(db_path, artist_id)
    return 1


async def liked_albums_loop(
    db_path: Path,
    *,
    first_delay: float = LIKED_ALBUMS_FIRST_DELAY,
    interval: float = LIKED_ALBUMS_INTERVAL,
    idle: float = LIKED_ALBUMS_IDLE,
    backoff: float = LIKED_ALBUMS_BACKOFF,
) -> None:
    """Фоновый догрев списков альбомов любимых артистов; штатно отменяется."""
    await asyncio.sleep(first_delay)
    cooled: dict[str, float] = {}
    while True:
        artist_id: str | None = None
        try:
            moment = time.monotonic()
            for key in [aid for aid, until in cooled.items() if until <= moment]:
                cooled.pop(key, None)
            artist_id = _stale_album_artist(db_path, skip=frozenset(cooled))
            if artist_id is not None:
                await _artist_albums(db_path, artist_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — фон не должен падать
            log.warning("альбомы артиста не обновлены: %s", type(exc).__name__)
            if artist_id is not None:
                cooled[artist_id] = time.monotonic() + backoff
            await asyncio.sleep(interval)
            continue
        await asyncio.sleep(interval if artist_id is not None else idle)


async def _album_track_cards(db_path: Path, album: dict) -> list[dict]:
    album_id = str(album.get("id"))
    payload = await catalog.deezer(
        f"/album/{album_id}/tracks", {"limit": 50}, db_path, ttl=ALBUM_TRACKS_TTL
    )
    album_ref = {
        "id": album_id,
        "title": album.get("title"),
        "cover": album.get("cover"),
        "cover_medium": album.get("cover_medium"),
        "cover_big": album.get("cover_big"),
        "cover_xl": album.get("cover_xl"),
        "release_date": album.get("release_date"),
    }
    raw: list[dict] = []
    for item in payload.get("data") or []:
        if not isinstance(item, dict):
            continue
        track = dict(item)
        track["album"] = album_ref
        raw.append(track)
    return wave._tracks(raw, "new")


async def _gather(calls):
    results = await asyncio.gather(*calls, return_exceptions=True)
    values: list = []
    errors: list[Exception] = []
    for result in results:
        if isinstance(result, Exception):
            values.append(None)
            errors.append(result)
        else:
            values.append(result)
    return values, errors


# --- полки -----------------------------------------------------------------


async def _new_releases_shelf(
    db_path: Path,
    user_id: str,
    now: datetime,
    errors: list[Exception],
    *,
    liked_keys: set,
    disliked: set[str],
    muted: set[str],
) -> dict | None:
    artist_ids = liked_artist_ids(db_path, user_id)
    if not artist_ids:
        return None
    # Кэш альбомов читаем у всех любимых артистов (это локальная база), а в сеть
    # идём только за свежими лайками: остальных догревает `liked_albums_loop`,
    # и их новинки тоже попадают на полку.
    albums_map: dict[str, list[dict]] = {}
    fetch_ids: list[str] = []
    for index, artist_id in enumerate(artist_ids):
        cached = _cached_artist_albums(db_path, artist_id)
        if cached is not None:
            albums_map[artist_id] = cached
        elif index < NEW_RELEASES_ARTISTS_MAX:
            fetch_ids.append(artist_id)
    album_errors: list[Exception] = []
    if fetch_ids:
        fetched, album_errors = await _gather(
            [_artist_albums(db_path, artist_id) for artist_id in fetch_ids]
        )
        for artist_id, albums in zip(fetch_ids, fetched):
            albums_map[artist_id] = albums or []
    errors += album_errors

    today = msk_now(now).date()
    releases: list[tuple[str, str, dict]] = []
    for artist_id in artist_ids:
        for album in albums_map.get(artist_id) or []:
            release_date = str(album.get("release_date") or "")
            if not is_fresh_release(release_date, today):
                continue
            releases.append((release_date, artist_id, album))
    if not releases:
        return None
    # Новое вперёд; порядок стабилен (artist_id уже отсортирован SQL).
    releases.sort(key=lambda item: item[0], reverse=True)

    tracks_by_release, track_errors = await _gather(
        [_album_track_cards(db_path, album) for _, _, album in releases]
    )
    errors += track_errors

    selected: list[dict] = []
    seen_keys: set = set()
    for (release_date, _artist_id, _album), cards in zip(releases, tracks_by_release):
        if len(selected) >= NEW_RELEASES_MAX:
            break
        age = release_age_days(release_date, today) or 0
        rotated = rotate_release_tracks(cards or [], age)
        kept = filter_home_tracks(
            rotated, liked_keys=liked_keys, disliked=disliked, muted=muted
        )
        for item in kept:
            key = wave.track_key(item)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            selected.append(item)
            if len(selected) >= NEW_RELEASES_MAX:
                break
    if not selected:
        return None
    return {
        "key": "new_releases",
        "kind": "new_releases",
        "genre": None,
        "title": "Новинки от любимых артистов",
        "tracks": selected,
    }


async def _genre_profile(
    db_path: Path, user_id: str, now: datetime
) -> tuple[list[dict], list[str]]:
    """Топ-4 зонтика вкуса + артисты профиля; профиль пуст → дефолтные жанры."""
    actions = wave._actions(db_path, user_id, now)
    base_taste = recommend.profile(actions, {})
    artist_weights = base_taste.get("artists") or {}
    top_ids = sorted(
        (
            aid
            for aid, weight in artist_weights.items()
            if float(weight or 0.0) > 0.0
        ),
        key=lambda aid: (-float(artist_weights[aid]), aid),
    )[: wave.MAX_TASTE_ARTISTS]
    if not top_ids:
        return [], list(DEFAULT_GENRES)

    names = {aid: wave._artist_name(db_path, aid) for aid in top_ids}
    resolved = await wave._resolve_genres(
        db_path, [(aid, names.get(aid, "")) for aid in top_ids]
    )
    umbrella_map = {
        aid: list(resolved.get(aid, {}).get("umbrellas") or ())
        for aid in top_ids
        if resolved.get(aid, {}).get("umbrellas")
    }
    taste = recommend.profile(actions, umbrella_map)
    # coverage=1.0 — все положительные зонтики по весу, берём топ-4 и добиваем дефолтами.
    ordered = mix.core_umbrellas(taste.get("tags") or {}, coverage=1.0)
    selected = ordered[:4]
    for default in DEFAULT_GENRES:
        if len(selected) >= 4:
            break
        if default not in selected:
            selected.append(default)
    taste_artists = [
        {
            "id": aid,
            "name": names.get(aid, ""),
            "weight": float(artist_weights[aid]),
            "umbrellas": list(resolved.get(aid, {}).get("umbrellas") or ()),
        }
        for aid in top_ids
    ]
    return taste_artists, selected


def _compose_shelf(
    candidates: list[dict],
    *,
    liked_keys: set,
    disliked: set[str],
    muted: set[str],
    max_tracks: int = GENRE_SHELF_MAX,
    per_artist: int = 2,
) -> list[dict]:
    kept = filter_home_tracks(
        candidates, liked_keys=liked_keys, disliked=disliked, muted=muted
    )
    # Раскладка по кругу между артистами: не больше `per_artist` треков с артиста
    # и никаких двух его треков подряд (свежие релизы + чарт перемешиваются
    # именами, а не блоками «по два с одного»).
    buckets: dict[str, list[dict]] = {}
    order: list[str] = []
    for item in kept:
        artist = str(item.get("artist_id") or item.get("artist") or "")
        if artist.startswith("ar_"):
            artist = artist[3:]
        key = artist or str(item.get("id") or "")
        bucket = buckets.setdefault(key, [])
        if len(bucket) >= per_artist:
            continue
        if key not in order:
            order.append(key)
        bucket.append(item)
    selected: list[dict] = []
    while len(selected) < max_tracks:
        progressed = False
        for key in order:
            bucket = buckets.get(key) or []
            if not bucket:
                continue
            selected.append(bucket.pop(0))
            progressed = True
            if len(selected) >= max_tracks:
                break
        if not progressed:
            break
    return selected


def _playable_leaves(
    db_path: Path,
    leaves: set[str],
    *,
    history_data: dict,
    disliked: set[str],
    muted: set[str],
) -> set[str]:
    """Листья, для которых после фильтров волны остаётся хотя бы один трек.

    `available_leaves` смотрит только на каталог; здесь учитываем те же
    исключения, что `wave._keep`: лайки/недавние прослушивания, дизлайки и
    заглушённых артистов. Иначе чип «Pop Punk» вёл бы в пустую волну.
    """
    if not leaves:
        return set()
    excluded = set(history_data.get("liked_keys") or ()) | set(
        history_data.get("played_keys") or ()
    )
    ordered = sorted(leaves)
    marks = ",".join("?" for _ in ordered)
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT DISTINCT tg.name AS name, t.id AS id, t.title AS title, "
            "ar.name AS artist, t.artist_id AS artist_id "
            "FROM track_genres tg "
            "JOIN tracks t ON t.id = tg.track_id "
            "LEFT JOIN artists ar ON ar.id = t.artist_id "
            f"WHERE tg.kind = 'leaf' AND tg.name IN ({marks})",
            ordered,
        ).fetchall()
    out: set[str] = set()
    for row in rows:
        track_id = str(row["id"] or "")
        if track_id in disliked:
            continue
        if muted and wave.deezer_artist_id(row["artist_id"]) in muted:
            continue
        key = wave.track_key({"artist": row["artist"], "title": row["title"]})
        if key in excluded:
            continue
        out.add(str(row["name"]))
    return out


async def _genre_shelf(
    db_path: Path,
    user_id: str,
    umbrella: str,
    errors: list[Exception],
    *,
    actions: list[dict],
    history_data: dict,
    disliked: set[str],
    muted: set[str],
    now: datetime,
) -> dict | None:
    """Жанровая полка = превью явной волны по зонтику + чипы поджанров."""
    try:
        preview = await wave._genre_wave(
            db_path,
            user_id,
            GENRE_SHELF_MAX,
            umbrella=umbrella,
            actions=actions,
            history_data=history_data,
            disliked=disliked,
            muted=muted,
            exclude_ids=(),
            moment=now,
            track_genres=True,
            discover=False,
        )
    except catalog.CatalogError as exc:
        errors.append(exc)
        return None
    selected = preview.get("tracks") or []
    if not selected:
        return None
    all_leaves = [leaf for leaf in LEAVES if LEAF_TO_UMBRELLA.get(leaf) == umbrella]
    available = track_genres.available_leaves(db_path, all_leaves)
    available = _playable_leaves(
        db_path,
        available,
        history_data=history_data,
        disliked=disliked,
        muted=muted,
    )
    # Пустой поджанр честно не показываем чипом: он всё равно вернул бы пусто.
    subgenres = [leaf for leaf in all_leaves if leaf in available]
    return {
        "key": f"genre:{umbrella}",
        "kind": "genre",
        "genre": umbrella,
        "title": umbrella,
        "subgenres": subgenres,
        "tracks": selected,
    }


async def _genre_shelves(
    db_path: Path,
    user_id: str,
    now: datetime,
    errors: list[Exception],
    *,
    actions: list[dict],
    history_data: dict,
    disliked: set[str],
    muted: set[str],
) -> list[dict]:
    _reps, umbrellas = await _genre_profile(db_path, user_id, now)
    shelves: list[dict] = []
    for umbrella in umbrellas:
        shelf = await _genre_shelf(
            db_path,
            user_id,
            umbrella,
            errors,
            actions=actions,
            history_data=history_data,
            disliked=disliked,
            muted=muted,
            now=now,
        )
        if shelf:
            shelves.append(shelf)
    return shelves


def _filter_chart_tracks(
    cards: list[dict], *, disliked: set[str], muted: set[str]
) -> list[dict]:
    """Чарты общие для всех: убираем только дизлайки, заглушенных и дубли."""
    seen = set()
    out: list[dict] = []
    for item in cards:
        if not isinstance(item, dict):
            continue
        track_id = str(item.get("id") or "")
        if not track_id or f"tr_{track_id}" in disliked:
            continue
        artist_id = str(item.get("artist_id") or "")
        if artist_id.startswith("ar_"):
            artist_id = artist_id[3:]
        if artist_id and artist_id in muted:
            continue
        key = wave.track_key(item)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
        if len(out) >= CHART_MAX:
            break
    return out


async def _work_music_shelf(
    db_path: Path,
    now: datetime,
    errors: list[Exception],
    *,
    liked_keys: set,
    disliked: set[str],
    muted: set[str],
) -> dict | None:
    try:
        raw = await stations.station_pool(db_path, stations.STATION_WORK)
    except catalog.CatalogError as exc:
        errors.append(exc)
        raw = []
    pool = rotate_work_pool(raw, msk_now(now).date())
    selected = _compose_shelf(
        wave._tracks(pool, "work"),
        liked_keys=liked_keys,
        disliked=disliked,
        muted=muted,
        max_tracks=WORK_SHELF_MAX,
    )
    if not selected:
        return None
    return {
        "key": "mood:work",
        "kind": "mood",
        "genre": None,
        "title": WORK_SHELF_TITLE,
        "tracks": selected,
    }


async def _chart_shelves(
    db_path: Path,
    *,
    disliked: set[str],
    muted: set[str],
) -> list[dict]:
    shelves: list[dict] = []
    for which, title in (("world", "Топ мира"), ("russia", "Топ России")):
        cards = read_chart(db_path, which)
        if not cards:
            continue
        selected = _filter_chart_tracks(cards, disliked=disliked, muted=muted)
        if not selected:
            continue
        shelves.append(
            {
                "key": f"chart:{which}",
                "kind": "chart",
                "genre": None,
                "title": title,
                "tracks": selected,
            }
        )
    return shelves


# --- оркестратор -----------------------------------------------------------


async def _build_shelves(
    db_path: Path, user_id: str, now: datetime
) -> tuple[list[dict], list[Exception]]:
    errors: list[Exception] = []
    history_data = wave.read_history(db_path, user_id)
    liked_keys = set(history_data.get("liked_keys") or ())
    disliked = wave._disliked_tracks(db_path, user_id)
    muted, _more = artist_prefs.read_prefs(db_path, user_id)
    actions = wave._actions(db_path, user_id, now)

    shelves: list[dict] = []
    new_releases = await _new_releases_shelf(
        db_path,
        user_id,
        now,
        errors,
        liked_keys=liked_keys,
        disliked=disliked,
        muted=muted,
    )
    if new_releases:
        shelves.append(new_releases)
    work = await _work_music_shelf(
        db_path,
        now,
        errors,
        liked_keys=liked_keys,
        disliked=disliked,
        muted=muted,
    )
    if work:
        shelves.append(work)
    shelves += await _genre_shelves(
        db_path,
        user_id,
        now,
        errors,
        actions=actions,
        history_data=history_data,
        disliked=disliked,
        muted=muted,
    )
    shelves += await _chart_shelves(db_path, disliked=disliked, muted=muted)
    return shelves, errors


def _resolve_cached_shelves(db_path: Path, shelves: list[dict]) -> list[dict]:
    """Старые id кэша полок → канон: после миграции дубль мог стать alias'ом.

    Кэш живёт 6 часов и переживает миграцию, поэтому отдавать из него id
    удалённого клона нельзя: клиент получил бы «Song not found» при клике.
    Заодно подставляем актуальные метаданные канона.
    """
    ids = {
        str(song.get("id"))
        for shelf in shelves
        if isinstance(shelf, dict)
        for song in shelf.get("songs") or []
        if isinstance(song, dict) and song.get("id")
    }
    if not ids:
        return shelves

    resolved: dict[str, str] = {}
    rows: dict[str, object] = {}
    with connect(db_path) as conn:
        for track_id in ids:
            canonical = resolve_track_id(conn, track_id)
            if canonical != track_id:
                resolved[track_id] = canonical
        if resolved:
            canonical_ids = sorted(set(resolved.values()))
            marks = ",".join("?" for _ in canonical_ids)
            for row in conn.execute(
                f"""
                SELECT t.id, t.title, t.album_id, t.artist_id, t.track_no, t.year,
                       t.duration, al.name AS album_name, ar.name AS artist_name
                FROM tracks t
                LEFT JOIN albums al ON al.id = t.album_id
                LEFT JOIN artists ar ON ar.id = t.artist_id
                WHERE t.id IN ({marks})
                """,
                canonical_ids,
            ):
                rows[row["id"]] = row

    if not resolved:
        return shelves
    for shelf in shelves:
        if not isinstance(shelf, dict):
            continue
        for song in shelf.get("songs") or []:
            if not isinstance(song, dict):
                continue
            canonical = resolved.get(str(song.get("id")))
            if canonical is None:
                continue
            song["id"] = canonical
            row = rows.get(canonical)
            if row is not None:
                song.update(
                    {
                        "parent": row["album_id"],
                        "title": row["title"],
                        "album": row["album_name"],
                        "artist": row["artist_name"],
                        "track": row["track_no"],
                        "year": row["year"],
                        "duration": row["duration"],
                        "coverArt": row["album_id"] or canonical,
                        "albumId": row["album_id"],
                        "artistId": row["artist_id"],
                    }
                )
    return shelves


def _cached_home(db_path: Path, cache_key: str) -> dict | None:
    cached = catalog.cache_get(db_path, cache_key, ttl=HOME_CACHE_TTL)
    if isinstance(cached, dict) and isinstance(cached.get("shelves"), list):
        return {
            "status": "ok",
            "shelves": _resolve_cached_shelves(db_path, cached["shelves"]),
        }
    return None


async def _build_and_cache_home(
    db_path: Path, user_id: str, now: datetime | None
) -> dict:
    moment = now or datetime.now(timezone.utc)
    shelves, errors = await _build_shelves(db_path, user_id, moment)
    all_tracks = [track for shelf in shelves for track in shelf.get("tracks", [])]
    if not all_tracks and errors:
        # Честная ошибка вместо пустой Главной: «Deezer недоступен» — не «музыки нет».
        raise catalog.CatalogError(str(errors[0]))

    mapping = wave.persist_tracks(db_path, all_tracks)
    years = wave.years_for(db_path, set(mapping.values()))
    with connect(db_path) as conn:
        disliked_canonical = {
            resolve_track_id(conn, str(row["track_id"]))
            for row in conn.execute(
                "SELECT track_id FROM dislikes WHERE user_id = ?", (user_id,)
            )
        }
    payload_shelves = []
    for shelf in shelves:
        songs: list[dict] = []
        seen_ids: set[str] = set()
        for track in shelf.get("tracks", []):
            raw_id = str(track.get("id"))
            canonical_id = mapping.get(raw_id, f"tr_{raw_id}")
            # Другое издание запрещённой песни сводится к тому же канону —
            # в полке оно не должно всплывать снова.
            if canonical_id in seen_ids or canonical_id in disliked_canonical:
                continue
            seen_ids.add(canonical_id)
            songs.append(
                wave.to_song(
                    track,
                    canonical_id=canonical_id,
                    year=years.get(canonical_id),
                )
            )
        payload = {
            "key": shelf["key"],
            "kind": shelf["kind"],
            "genre": shelf.get("genre"),
            "title": shelf.get("title") or "",
            "songs": songs,
        }
        if shelf.get("kind") == "genre" or shelf.get("subgenres") is not None:
            payload["subgenres"] = list(shelf.get("subgenres") or ())
        payload_shelves.append(payload)
    catalog.cache_put(db_path, f"home:{user_id}", {"shelves": payload_shelves})
    return {"status": "ok", "shelves": payload_shelves}


async def home_shelves(
    db_path: Path, user_id: str, *, force: bool = False, now: datetime | None = None
) -> dict:
    """Полки Главной для пользователя; кэш 6 часов, `force` пересобирает.

    Сборка идёт под замком пользователя: пока телефон собирает полки, второй
    запрос (ПК или повтор после таймаута) ждёт и получает уже готовый кэш,
    а не запускает вторую сборку поверх первой.
    """
    cache_key = f"home:{user_id}"
    if not force:
        cached = _cached_home(db_path, cache_key)
        if cached is not None:
            return cached
    async with _build_lock(user_id):
        if not force:
            # Пока ждали чужую сборку, кэш уже мог наполниться.
            cached = _cached_home(db_path, cache_key)
            if cached is not None:
                return cached
        return await _build_and_cache_home(db_path, user_id, now)
