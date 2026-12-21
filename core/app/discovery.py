"""Поведенческая графа YouTube как источник кандидатов для пула волны.

Два сигнала: Mix/радио по уже известному видео-id (`list=RD...`) и поиск по
запросу жанра/поджанра. `yt-dlp` отдаёт только имена (артист + название),
которые резолвятся через поиск Deezer в карточки каталога. Сырьё и готовые
карточки кэшируются в `catalog_cache` на неделю.

В пользовательском запросе волна читает только кэш; при промахе добор уходит
фоном (`schedule_*`). Сеть и подпроцесс — в `asyncio.to_thread`, ошибки не
бросаются наружу.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

from . import catalog, matching, youtube_meta
from .db import connect
from .tracks import resolve_track_id

log = logging.getLogger("dmu.discovery")

DISCOVERY_TTL = 7 * 24 * 3600
YTDLP_TIMEOUT = 30.0
SEARCH_LIMIT = 15
DISCOVERY_LIMIT = 10

SPACES = re.compile(r"\s+")
_NOISE = re.compile(
    r"\s*[\(\[](?:official\s+video|official\s+audio|official\s+music\s+video|"
    r"lyrics?|lyric\s+video|visuali[sz]er|audio|video|hd|4k)[\)\]]",
    re.IGNORECASE,
)

_background_tasks: set[asyncio.Task] = set()


def _norm(value: Any) -> str:
    return SPACES.sub(" ", str(value or "").strip().casefold())


def _clean_title(text: str) -> str:
    cleaned = _NOISE.sub("", str(text or "")).strip(" -–—|")
    return SPACES.sub(" ", cleaned).strip()


def _split_title(title: str) -> tuple[str, str]:
    for sep in (" - ", " – ", " — ", " | "):
        if sep in title:
            left, right = title.split(sep, 1)
            return _clean_title(left), _clean_title(right)
    return "", _clean_title(title)


def parse_names(entries: Any, limit: int = DISCOVERY_LIMIT) -> list[dict]:
    """Выдача yt-dlp (flat) → `[{artist, title}]`, без дублей и пустых."""
    if not isinstance(entries, list):
        return []
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    cap = max(0, int(limit))
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        title_raw = str(entry.get("title") or "").strip()
        track = _clean_title(str(entry.get("track") or ""))
        artist = _clean_title(str(entry.get("artist") or entry.get("creator") or ""))
        uploader = str(entry.get("uploader") or entry.get("channel") or "").strip()
        if not track:
            split_artist, split_title = _split_title(title_raw)
            if split_artist:
                artist = artist or split_artist
                track = split_title
            else:
                track = split_title
        if not artist and uploader:
            artist = re.sub(r"\s*-\s*topic\s*$", "", uploader, flags=re.IGNORECASE).strip()
        if not artist or not track:
            continue
        key = (_norm(artist), _norm(track))
        if key in seen:
            continue
        seen.add(key)
        out.append({"artist": artist, "title": track})
        if len(out) >= cap:
            break
    return out


def pick_deezer_track(entries: Any, artist: str, title: str) -> dict | None:
    """Точное совпадение артист+название в выдаче `/search` Deezer."""
    if not isinstance(entries, list):
        return None
    want = matching.track_key(artist, title)
    if not want[1]:
        return None
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        name = str((raw.get("artist") or {}).get("name") or "")
        raw_title = str(raw.get("title_short") or raw.get("title") or "")
        if matching.track_key(name, raw_title) == want:
            return raw
    return None


def _mix_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}"


def _tag_key(tag: str) -> str:
    return f"yt:tag:{_norm(tag)}"


def _mix_key(video_id: str) -> str:
    return f"yt:mix:{video_id}"


def _tag_tracks_key(tag: str) -> str:
    return f"yt:tag_tracks:{_norm(tag)}"


def _mix_tracks_key(video_id: str) -> str:
    return f"yt:mix_tracks:{video_id}"


def _run_flat(target: str, *, timeout: float = YTDLP_TIMEOUT) -> list[dict] | None:
    """Flat-выгрузка YouTube (микс/поиск) без скачивания. Сбой → None."""
    command = [
        sys.executable,
        "-m",
        "yt_dlp",
        "--flat-playlist",
        "--dump-single-json",
        "--skip-download",
        "--no-warnings",
        "--quiet",
        "--ignore-errors",
        target,
    ]
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("discovery: yt-dlp не отработал: %s", type(exc).__name__)
        return None
    # С `--ignore-errors` один недоступный ролик даёт код 1 при валидном JSON
    # в stdout; выбрасывать такую выдачу нельзя.
    raw = done.stdout or ""
    if not raw.strip():
        if done.returncode != 0:
            log.warning("discovery: yt-dlp завершился с кодом %s", done.returncode)
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        if done.returncode != 0:
            log.warning("discovery: yt-dlp завершился с кодом %s", done.returncode)
        log.warning("discovery: yt-dlp вернул не JSON")
        return None
    if done.returncode != 0:
        log.info("discovery: yt-dlp вернул частичный JSON (код %s)", done.returncode)
    if isinstance(payload, dict):
        entries = payload.get("entries")
        if isinstance(entries, list):
            return [item for item in entries if isinstance(item, dict)]
        if payload.get("id") and payload.get("title"):
            return [payload]
        return []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return None


def _cached_items(payload: Any) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    raw = payload.get("items")
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        artist = str(item.get("artist") or "").strip()
        title = str(item.get("title") or "").strip()
        if artist and title:
            out.append({"artist": artist, "title": title})
    return out


def _cached_tracks(payload: Any) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    raw = payload.get("tracks")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _schedule(coro) -> asyncio.Task | None:
    """Фоновая догрузка; в тестах подменяется, чтобы не ходить в сеть."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        return None
    task = loop.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


def _stored_video_id(db_path: Path, track_id: str) -> str | None:
    target = str(track_id or "").strip()
    if not target:
        return None
    with connect(db_path) as conn:
        canonical = resolve_track_id(conn, target)
        row = conn.execute(
            "SELECT ref, payload FROM track_sources WHERE track_id = ? AND provider = 'youtube'",
            (canonical,),
        ).fetchone()
    if row is None:
        return None
    if row["ref"]:
        return str(row["ref"])
    try:
        payload = json.loads(row["payload"])
    except (TypeError, ValueError):
        return None
    if isinstance(payload, dict):
        value = payload.get("video_id") or payload.get("id")
        if value:
            return str(value)
    return None


async def _video_id_for(db_path: Path, artist: str, title: str) -> str | None:
    artist = str(artist or "").strip()
    title = str(title or "").strip()
    if not artist or not title:
        return None
    key = f"yt:vid:{_norm(artist)}:{_norm(title)}"
    cached = catalog.cache_get(db_path, key, ttl=DISCOVERY_TTL)
    if cached is not None:
        value = cached.get("id")
        return str(value) if value else None
    entries = await asyncio.to_thread(_run_flat, f"ytsearch1:{artist} {title}")
    if entries is None:
        return None
    best = youtube_meta.pick_candidate(entries, artist, title)
    video_id = str(best.get("id")) if best and best.get("id") else None
    catalog.cache_put(db_path, key, {"id": video_id})
    return video_id


async def search_tag(db_path: Path, tag: str, *, limit: int = DISCOVERY_LIMIT) -> list[dict]:
    """Имена роликов по запросу «<жанр/поджанр> mix» с кэшем на неделю."""
    cleaned = SPACES.sub(" ", str(tag or "").strip())
    if not cleaned:
        return []
    key = _tag_key(cleaned)
    cached = catalog.cache_get(db_path, key, ttl=DISCOVERY_TTL)
    if cached is not None:
        return _cached_items(cached)[: max(0, int(limit))]
    entries = await asyncio.to_thread(_run_flat, f"ytsearch{SEARCH_LIMIT}:{cleaned} mix")
    if entries is None:
        return []
    names = parse_names(entries, limit=DISCOVERY_LIMIT)
    catalog.cache_put(db_path, key, {"items": names})
    return names[: max(0, int(limit))]


async def _mix_names(db_path: Path, video_id: str) -> list[dict]:
    key = _mix_key(video_id)
    cached = catalog.cache_get(db_path, key, ttl=DISCOVERY_TTL)
    if cached is not None:
        return _cached_items(cached)
    entries = await asyncio.to_thread(_run_flat, _mix_url(video_id))
    if entries is None:
        return []
    names = parse_names(entries, limit=DISCOVERY_LIMIT)
    catalog.cache_put(db_path, key, {"items": names})
    return names


async def related_for_track(
    db_path: Path,
    track_id: str,
    *,
    artist: str = "",
    title: str = "",
) -> list[dict]:
    """Имена из Mix/радио YouTube по сохранённому видео-id (или фоновым поиском)."""
    video_id = _stored_video_id(db_path, track_id)
    if not video_id:
        video_id = await _video_id_for(db_path, artist, title)
    if not video_id:
        return []
    return await _mix_names(db_path, video_id)


async def resolve_names(
    db_path: Path, names: Iterable[dict], *, limit: int = DISCOVERY_LIMIT
) -> list[dict]:
    """Имена артист+название → сырые карточки Deezer (точное совпадение)."""
    out: list[dict] = []
    seen: set[str] = set()
    cap = max(0, int(limit))
    if cap == 0:
        return out
    for item in names:
        if not isinstance(item, dict):
            continue
        artist = str(item.get("artist") or "").strip()
        title = str(item.get("title") or "").strip()
        if not artist or not title:
            continue
        try:
            payload = await catalog.deezer(
                "/search",
                {"q": f"{artist} {title}".strip(), "limit": 3},
                db_path,
                ttl=DISCOVERY_TTL,
            )
        except catalog.CatalogError:
            continue
        if not isinstance(payload, dict):
            continue
        chosen = pick_deezer_track(payload.get("data") or [], artist, title)
        if chosen is None:
            continue
        track_id = str(chosen.get("id") or "")
        if not track_id or track_id in seen:
            continue
        seen.add(track_id)
        out.append(chosen)
        if len(out) >= cap:
            break
    return out


def cached_tag_tracks(db_path: Path, tag: str) -> list[dict] | None:
    """Готовые карточки из кэша поиска по тегу; `None` — кэша ещё нет."""
    cleaned = SPACES.sub(" ", str(tag or "").strip())
    if not cleaned:
        return None
    cached = catalog.cache_get(db_path, _tag_tracks_key(cleaned), ttl=DISCOVERY_TTL)
    if cached is None:
        return None
    return _cached_tracks(cached)


def cached_mix_tracks(db_path: Path, track_id: str) -> list[dict] | None:
    """Готовые карточки Mix по треку; `None` — нет id или кэша."""
    video_id = _stored_video_id(db_path, track_id)
    if not video_id:
        return None
    cached = catalog.cache_get(db_path, _mix_tracks_key(video_id), ttl=DISCOVERY_TTL)
    if cached is None:
        return None
    return _cached_tracks(cached)


async def warm_tag(
    db_path: Path, tag: str, *, limit: int = DISCOVERY_LIMIT
) -> list[dict]:
    """Фон: поиск по тегу → резолв в Deezer → кэш готовых карточек."""
    cleaned = SPACES.sub(" ", str(tag or "").strip())
    if not cleaned:
        return []
    existing = cached_tag_tracks(db_path, cleaned)
    if existing is not None:
        return existing
    names = await search_tag(db_path, cleaned, limit=DISCOVERY_LIMIT)
    if not names:
        return []
    tracks = await resolve_names(db_path, names, limit=limit)
    if tracks:
        catalog.cache_put(db_path, _tag_tracks_key(cleaned), {"tracks": tracks})
    return tracks


async def warm_for_track(
    db_path: Path,
    track_id: str,
    *,
    artist: str = "",
    title: str = "",
    limit: int = DISCOVERY_LIMIT,
) -> list[dict]:
    """Фон: Mix по треку → резолв в Deezer → кэш готовых карточек."""
    video_id = _stored_video_id(db_path, track_id)
    if not video_id:
        video_id = await _video_id_for(db_path, artist, title)
    if not video_id:
        return []
    existing = catalog.cache_get(db_path, _mix_tracks_key(video_id), ttl=DISCOVERY_TTL)
    if existing is not None:
        return _cached_tracks(existing)
    names = await _mix_names(db_path, video_id)
    if not names:
        return []
    tracks = await resolve_names(db_path, names, limit=limit)
    if tracks:
        catalog.cache_put(db_path, _mix_tracks_key(video_id), {"tracks": tracks})
    return tracks


def schedule_warm_tag(db_path: Path, tag: str) -> asyncio.Task | None:
    return _schedule(warm_tag(db_path, tag))


def schedule_warm_track(
    db_path: Path, track_id: str, *, artist: str = "", title: str = ""
) -> asyncio.Task | None:
    return _schedule(warm_for_track(db_path, track_id, artist=artist, title=title))


__all__ = [
    "DISCOVERY_LIMIT",
    "DISCOVERY_TTL",
    "SEARCH_LIMIT",
    "YTDLP_TIMEOUT",
    "cached_mix_tracks",
    "cached_tag_tracks",
    "parse_names",
    "pick_deezer_track",
    "related_for_track",
    "resolve_names",
    "schedule_warm_tag",
    "schedule_warm_track",
    "search_tag",
    "warm_for_track",
    "warm_tag",
]
