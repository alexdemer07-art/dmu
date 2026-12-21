"""Станции — бесконечные тематические волны.

Сейчас одна: «Музыка для работы» — инструментальный lo-fi. Полка на Главной и
волна (`station=work`) берут треки из одного и того же пула редакционного
плейлиста Deezer, поэтому кнопка «играть» на полке не заканчивается через 20
треков, а дозаправляется, пока слушатель не выключит.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Iterable

from . import catalog

STATION_WORK = "work"
WORK_PLAYLIST_ID = "6399372064"
WORK_PLAYLIST_LIMIT = 200
WORK_SEARCH_QUERY = "lofi instrumental"
WORK_SHELF_TITLE = "Музыка для работы"
WORK_SHELF_MAX = 20
WORK_SHELF_POOL = 60
STATION_CACHE_TTL = 3600

STATIONS: dict[str, dict] = {
    STATION_WORK: {
        "title": WORK_SHELF_TITLE,
        "playlist_id": WORK_PLAYLIST_ID,
        "playlist_limit": WORK_PLAYLIST_LIMIT,
        "search_query": WORK_SEARCH_QUERY,
    },
}

# Маркеры вокала в названии/версии: explicit-трек или «feat.» в lo-fi полку не пускаем.
_VOCAL_MARKERS = re.compile(
    r"\b(feat|ft\.?|vocal|vocals|lyrics|a\s*capp?ella|acapella|singer)\b", re.IGNORECASE
)


def is_instrumental_track(track: dict) -> bool:
    """Трек без слов: не explicit и в названии/версии нет маркеров вокала."""
    if track.get("explicit_lyrics"):
        return False
    text = " ".join(
        str(track.get(key) or "") for key in ("title", "title_short", "title_version")
    )
    return not _VOCAL_MARKERS.search(text)


def rotate_work_pool(
    tracks: list[dict], today: date, pool: int = WORK_SHELF_POOL
) -> list[dict]:
    """Дневное окно для полки: сдвиг на `WORK_SHELF_MAX` треков в сутки."""
    if not tracks:
        return []
    start = (today.toordinal() * WORK_SHELF_MAX) % len(tracks)
    rotated = tracks[start:] + tracks[:start]
    return rotated[:pool]


def _bare(value: object) -> str:
    text = str(value or "").strip()
    return text[3:] if text.startswith("tr_") else text


def select_station_tracks(
    pool: list[dict],
    *,
    limit: int,
    exclude_ids: Iterable[str] = (),
    disliked: set[str] | frozenset[str] = frozenset(),
    muted: set[str] | frozenset[str] = frozenset(),
) -> list[dict]:
    """Кусок станции: чистый, без заглушенных и дизлайков, без повторов в очереди.

    Когда пул кончился (все треки уже в `exclude`), идём по кругу — станция
    бесконечная, а не обрывается после одного прохода плейлиста.
    """
    want = max(1, int(limit))
    excluded = {_bare(value) for value in exclude_ids if _bare(value)}
    allowed: list[dict] = []
    seen: set[str] = set()
    for item in pool:
        if not isinstance(item, dict):
            continue
        track_id = str(item.get("id") or "")
        if not track_id or track_id in seen:
            continue
        if f"tr_{track_id}" in disliked or track_id in disliked:
            continue
        raw_artist = item.get("artist")
        artist_id = (
            raw_artist.get("id") if isinstance(raw_artist, dict) else item.get("artist_id")
        )
        artist_key = _bare(artist_id)
        if artist_key and (artist_key in muted or f"ar_{artist_key}" in muted):
            continue
        seen.add(track_id)
        allowed.append(item)

    fresh = [item for item in allowed if str(item.get("id")) not in excluded]
    chosen = fresh[:want]
    taken = {str(item.get("id")) for item in chosen}
    for item in allowed:
        if len(chosen) >= want:
            break
        track_id = str(item.get("id"))
        if track_id in taken:
            continue
        taken.add(track_id)
        chosen.append(item)
    index = 0
    while len(chosen) < want and allowed:
        item = allowed[index % len(allowed)]
        index += 1
        chosen.append(item)
    return chosen


async def station_pool(db_path: Path, key: str) -> list[dict]:
    """Сырой пул станции из Deezer: инструментальный, с фоллбэком в поиск.

    Ошибки Deezer не глотаем: если и плейлист, и поиск упали, отдаём
    `CatalogError`, чтобы клиент показал «сервер недоступен», а не «волна
    кончилась». Пустой ответ без ошибки — честный пустой пул.
    """
    config = STATIONS.get(key)
    if config is None:
        return []
    first_error: catalog.CatalogError | None = None
    raw: list[dict] = []
    try:
        payload = await catalog.deezer(
            f"/playlist/{config['playlist_id']}/tracks",
            {"limit": config["playlist_limit"]},
            db_path,
            ttl=STATION_CACHE_TTL,
        )
        raw = [
            item
            for item in payload.get("data") or []
            if isinstance(item, dict) and is_instrumental_track(item)
        ]
    except catalog.CatalogError as exc:
        first_error = exc
    if not raw:
        try:
            payload = await catalog.deezer(
                "/search",
                {"q": config["search_query"], "limit": 25},
                db_path,
                ttl=STATION_CACHE_TTL,
            )
            raw = [
                item
                for item in payload.get("data") or []
                if isinstance(item, dict) and is_instrumental_track(item)
            ]
        except catalog.CatalogError as exc:
            first_error = first_error or exc
    if not raw and first_error is not None:
        raise first_error
    return raw
