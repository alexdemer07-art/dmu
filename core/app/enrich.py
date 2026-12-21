"""Фоновое обогащение треков метаданными источников.

Очередь (`track_enrich_queue`) наполняют кандидаты пула волны; следом идут
лайкнутые треки всех пользователей без свежих данных. На шаг берётся одна
цель: жанр альбома Deezer (кэш) и/или метаданные YouTube (`youtube_meta`).
Сеть и подпроцесс — только в фоне: пользовательский запрос волны ничего не
ждёт. Ошибка источника не теряет цель: растут `attempts`/backoff, а свежий
положительный ответ живёт 30 дней, пустой — 7.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import catalog, genres, sources, track_genres, youtube_meta
from .db import connect
from .tracks import resolve_track_id

log = logging.getLogger("dmu.enrich")

TRACK_SOURCE_TTL = 30 * 24 * 3600
EMPTY_SOURCE_TTL = 7 * 24 * 3600
QUEUE_KEEP_DAYS = 7

ENRICH_FIRST_DELAY = 180.0
ENRICH_INTERVAL = 20.0
ENRICH_IDLE = 300.0
ENRICH_BACKOFF = 600.0
# Повторные ошибки одной цели не крутятся по кругу каждые 10 минут: пауза
# удваивается вплоть до суток, иначе битые треки навсегда занимают голову
# очереди и постоянно будят yt-dlp на VPS.
ENRICH_MAX_BACKOFF = 24 * 3600.0


async def _wait(seconds: float) -> None:
    """Единственная точка сна цикла: тесты подменяют её, не спят по-настоящему."""
    await asyncio.sleep(max(0.0, float(seconds)))


def _card_track_id(card: Any) -> str | None:
    if isinstance(card, str):
        value = card.strip()
        return value or None
    if not isinstance(card, Mapping):
        return None
    raw = card.get("track_id") or card.get("id")
    value = str(raw or "").strip()
    if not value:
        return None
    if value.startswith("tr_"):
        return value
    return f"tr_{value}" if value.isdigit() else value


def _duration(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def enqueue_tracks(
    db_path: Path, cards: Iterable[Any], *, priority: int = 0
) -> int:
    """Ставит карточки/треки в очередь обогащения; возвращает число целей."""
    prepared: list[tuple[str, str | None, str | None, int | None, int]] = []
    for card in cards:
        track_id = _card_track_id(card)
        if not track_id:
            continue
        if isinstance(card, Mapping):
            title = str(card.get("title") or "").strip() or None
            artist = str(card.get("artist") or "").strip() or None
            duration = _duration(card.get("duration"))
        else:
            title = artist = duration = None
        prepared.append((track_id, title, artist, duration, int(priority)))
    if not prepared:
        return 0
    count = 0
    with connect(db_path) as conn:
        for track_id, title, artist, duration, prio in prepared:
            canonical = resolve_track_id(conn, track_id)
            conn.execute(
                "INSERT INTO track_enrich_queue(track_id, title, artist, duration, priority) "
                "VALUES(?, ?, ?, ?, ?) ON CONFLICT(track_id) DO UPDATE SET "
                "title = COALESCE(excluded.title, track_enrich_queue.title), "
                "artist = COALESCE(excluded.artist, track_enrich_queue.artist), "
                "duration = COALESCE(excluded.duration, track_enrich_queue.duration), "
                "priority = MAX(track_enrich_queue.priority, excluded.priority)",
                (canonical, title, artist, duration, prio),
            )
            count += 1
    return count


def prune_queue(db_path: Path, keep_days: int = QUEUE_KEEP_DAYS) -> int:
    """Убирает старые заявки пула, чтобы очередь не росла вечно."""
    with connect(db_path) as conn:
        cursor = conn.execute(
            "DELETE FROM track_enrich_queue WHERE created_at < datetime('now', ?)",
            (f"-{max(1, int(keep_days))} days",),
        )
        return cursor.rowcount or 0


def _payload_is_empty(provider: str, payload: Any) -> bool:
    if not isinstance(payload, Mapping):
        return True
    if provider == "youtube":
        return bool(payload.get("status") == "no_match")
    if provider == "deezer":
        genres_raw = payload.get("genres")
        return not isinstance(genres_raw, list) or not genres_raw
    return False


def _source_state(
    conn, track_id: str, provider: str
) -> str:
    """`fresh` | `stale` | `missing` для строки `track_sources`."""
    row = conn.execute(
        "SELECT payload, fetched_at FROM track_sources WHERE track_id = ? AND provider = ?",
        (track_id, provider),
    ).fetchone()
    if row is None:
        return "missing"
    try:
        payload = json.loads(row["payload"])
    except (TypeError, ValueError):
        payload = None
    ttl = (
        EMPTY_SOURCE_TTL
        if _payload_is_empty(provider, payload)
        else TRACK_SOURCE_TTL
    )
    fresh = conn.execute(
        "SELECT ? > datetime('now', ?) AS fresh",
        (row["fetched_at"], f"-{max(0, int(ttl))} seconds"),
    ).fetchone()["fresh"]
    return "fresh" if fresh else "stale"


def _track_details(conn, track_id: str) -> dict:
    row = conn.execute(
        """
        SELECT t.id AS id, t.title AS title, t.duration AS duration,
               t.album_id AS album_id, ar.name AS artist
          FROM tracks t
          LEFT JOIN artists ar ON ar.id = t.artist_id
         WHERE t.id = ?
        """,
        (track_id,),
    ).fetchone()
    if row is None:
        return {}
    return {
        "title": str(row["title"] or ""),
        "artist": str(row["artist"] or ""),
        "duration": _duration(row["duration"]),
        "album_id": str(row["album_id"] or "").removeprefix("al_") or None,
    }


def _needs_source(conn, track_id: str, album_id: str | None, provider: str) -> bool:
    if provider == "deezer" and not album_id:
        return False
    return _source_state(conn, track_id, provider) != "fresh"


def next_target(
    db_path: Path, *, skip: frozenset[str] | set[str] = frozenset()
) -> dict | None:
    """Следующая цель: сначала очередь пула, потом лайкнутые без свежих данных."""
    skipped = {str(item) for item in skip if str(item or "").strip()}
    with connect(db_path) as conn:
        queue_rows = conn.execute(
            "SELECT track_id, title, artist, duration, priority, attempts, created_at "
            "FROM track_enrich_queue ORDER BY priority DESC, created_at, track_id"
        ).fetchall()
        for row in queue_rows:
            canonical = resolve_track_id(conn, str(row["track_id"]))
            if canonical in skipped:
                continue
            details = _track_details(conn, canonical)
            return {
                "track_id": canonical,
                "title": details.get("title") or row["title"] or "",
                "artist": details.get("artist") or row["artist"] or "",
                "duration": details.get("duration")
                if details.get("duration") is not None
                else _duration(row["duration"]),
                "album_id": details.get("album_id"),
                "from_queue": True,
                "priority": int(row["priority"] or 0),
                "attempts": int(row["attempts"] or 0),
            }

        liked_rows = conn.execute(
            """
            SELECT t.id AS track_id, t.title AS title, t.duration AS duration,
                   t.album_id AS album_id, ar.name AS artist,
                   MAX(l.created_at) AS last_like
              FROM likes l
              JOIN tracks t ON t.id = l.track_id
              LEFT JOIN artists ar ON ar.id = t.artist_id
             WHERE t.artist_id IS NOT NULL
             GROUP BY t.id
             ORDER BY last_like DESC, t.id
            """
        ).fetchall()
        for row in liked_rows:
            canonical = resolve_track_id(conn, str(row["track_id"]))
            if canonical in skipped:
                continue
            album_id = str(row["album_id"] or "").removeprefix("al_") or None
            if not _needs_source(conn, canonical, album_id, "deezer") and not _needs_source(
                conn, canonical, album_id, "youtube"
            ):
                continue
            return {
                "track_id": canonical,
                "title": str(row["title"] or ""),
                "artist": str(row["artist"] or ""),
                "duration": _duration(row["duration"]),
                "album_id": album_id,
                "from_queue": False,
                "priority": 0,
                "attempts": 0,
            }
    return None


def _album_genres(payload: Any) -> list[str]:
    if not isinstance(payload, Mapping):
        return []
    raw = payload.get("genres")
    if isinstance(raw, Mapping):
        items = raw.get("data") or []
    elif isinstance(raw, list):
        items = raw
    else:
        items = []
    return [
        str(item["name"])
        for item in items
        if isinstance(item, Mapping) and item.get("name")
    ]


async def enrich_one(
    db_path: Path, *, skip: frozenset[str] | set[str] = frozenset()
) -> dict | None:
    """Один шаг обогащения. `None` — целей нет.

    Возвращает `{"track_id", "state": "done"|"error", "fetched", "errors"}`.
    Ошибка не удаляет строку очереди: растут `attempts`/`last_error`, а цикл
    ставит трек на backoff.
    """
    target = next_target(db_path, skip=skip)
    if target is None:
        return None
    track_id = target["track_id"]
    album_id = target.get("album_id")
    with connect(db_path) as conn:
        need_deezer = _needs_source(conn, track_id, album_id, "deezer")
        need_youtube = _needs_source(conn, track_id, album_id, "youtube")

    fetched: list[str] = []
    errors: list[str] = []

    if need_deezer and album_id:
        try:
            payload = await catalog.deezer(
                f"/album/{album_id}", {}, db_path, ttl=genres.ALBUM_GENRE_TTL
            )
        except catalog.CatalogError:
            errors.append("deezer")
        else:
            names = _album_genres(payload)
            track_genres.save_evidence(
                db_path,
                track_id,
                "deezer",
                {"album_id": str(album_id), "genres": names},
            )
            fetched.append("deezer")

    if need_youtube:
        artist = str(target.get("artist") or "").strip()
        title = str(target.get("title") or "").strip()
        if not artist or not title:
            errors.append("youtube")
        else:
            meta = await asyncio.to_thread(
                youtube_meta.fetch_meta,
                artist,
                title,
                target.get("duration"),
            )
            if meta is None:
                errors.append("youtube")
            else:
                track_genres.save_evidence(db_path, track_id, "youtube", meta)
                fetched.append("youtube")

    state = "error" if errors else "done"
    with connect(db_path) as conn:
        if errors:
            conn.execute(
                "UPDATE track_enrich_queue SET attempts = attempts + 1, "
                "last_error = ? WHERE track_id = ?",
                (",".join(errors), track_id),
            )
        elif target.get("from_queue"):
            conn.execute(
                "DELETE FROM track_enrich_queue WHERE track_id = ?", (track_id,)
            )
    return {
        "track_id": track_id,
        "state": state,
        "fetched": fetched,
        "errors": errors,
    }


async def enrich_loop(
    db_path: Path,
    *,
    first_delay: float = ENRICH_FIRST_DELAY,
    interval: float = ENRICH_INTERVAL,
    idle: float = ENRICH_IDLE,
    backoff: float = ENRICH_BACKOFF,
    max_backoff: float = ENRICH_MAX_BACKOFF,
) -> None:
    """Фоновый добор метаданных. Уступает живому поиску трека и отменяется штатно."""
    await _wait(first_delay)
    cooled: dict[str, float] = {}
    failures: dict[str, int] = {}
    while True:
        try:
            now = time.monotonic()
            for key in [key for key, until in cooled.items() if until <= now]:
                cooled.pop(key, None)
            if sources.is_resolving():
                await _wait(interval)
                continue
            result = await enrich_one(db_path, skip=frozenset(cooled))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — фон не должен падать
            log.warning("обогащение: шаг не удался: %s", type(exc).__name__)
            await _wait(interval)
            continue
        if result is None:
            await _wait(idle)
        elif result.get("state") == "error":
            track_id = str(result["track_id"])
            streak = failures.get(track_id, 0) + 1
            failures[track_id] = streak
            base = max(0.0, float(backoff))
            delay = min(max(0.0, float(max_backoff)), base * (2 ** (streak - 1)))
            cooled[track_id] = time.monotonic() + delay
            await _wait(interval)
        else:
            if result.get("track_id"):
                failures.pop(str(result["track_id"]), None)
            await _wait(interval if result.get("fetched") else idle)


__all__ = [
    "EMPTY_SOURCE_TTL",
    "ENRICH_BACKOFF",
    "ENRICH_FIRST_DELAY",
    "ENRICH_IDLE",
    "ENRICH_INTERVAL",
    "QUEUE_KEEP_DAYS",
    "TRACK_SOURCE_TTL",
    "enqueue_tracks",
    "enrich_loop",
    "enrich_one",
    "next_target",
    "prune_queue",
]
