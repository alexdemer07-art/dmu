"""Дневные чарты мира и РФ: общие для всех снимки в `meta`.

Почему снимок, а не запрос на каждый заход: чарт одинаков для всех
пользователей, а резолв РФ-чарта (Яндекс → строки → поиск в Deezer) — это
десятки запросов к Deezer. Поэтому снимок собирается один раз в день в
00:00 МСК фоновой задачей и лежит в `meta`; `/api/home` просто читает его.

`meta` уже есть в схеме — миграций нет.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from . import catalog, importer
from .db import connect

log = logging.getLogger("dmu.charts")

# Москва — фиксированный UTC+3 без перехода на летнее время.
MSK = timezone(timedelta(hours=3))
WORLD_KEY = "chart_world"
RUSSIA_KEY = "chart_russia"
_META_KEYS = {"world": WORLD_KEY, "russia": RUSSIA_KEY}

CHART_LIMIT = 30
# Сколько строк чарта резолвим: нужно 30 совпадений, поэтому берём запас —
# часть треков в Deezer не найдётся.
RUSSIA_RESOLVE_LIMIT = 100
DEEZER_CHART_TTL = 3600
DEEZER_SEARCH_TTL = 6 * 3600
# Apple Music RSS: чарт России. Публичный Яндекс-API отдаёт с эстонского IP
# 451 (геоблок), поэтому источник тот же по смыслу — официальный чарт страны —
# но доступный с сервера. Резолв в Deezer — по строке «Артист - Название».
APPLE_RUSSIA_URL = (
    "https://rss.marketingtools.apple.com/api/v2/ru/music/most-played/100/songs.json"
)
APPLE_TIMEOUT = 20


# --- чистые функции времени ------------------------------------------------


def msk_now(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(MSK)


def msk_date(now: datetime | None = None) -> str:
    return msk_now(now).strftime("%Y-%m-%d")


def next_midnight_msk(now: datetime | None = None) -> datetime:
    """Ближайшие 00:00 МСК строго после `now` (ровно в полночь — следующие сутки)."""
    local = msk_now(now)
    tomorrow = (local + timedelta(days=1)).date()
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=MSK)


# --- хранилище снимков -----------------------------------------------------


def _read_payload(db_path: Path, which: str) -> dict | None:
    key = _META_KEYS.get(which)
    if key is None:
        return None
    with connect(db_path) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    if row is None or not row["value"]:
        return None
    try:
        payload = json.loads(row["value"])
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def read_chart(db_path: Path, which: str) -> list[dict]:
    """Снимок чарта как список карточек треков; нет/битый JSON → пусто."""
    payload = _read_payload(db_path, which)
    if not payload:
        return []
    tracks = payload.get("tracks")
    if not isinstance(tracks, list):
        return []
    return [item for item in tracks if isinstance(item, dict)]


def snapshot_date(db_path: Path, which: str) -> str | None:
    payload = _read_payload(db_path, which)
    if not payload:
        return None
    value = payload.get("date_msk")
    return str(value) if value else None


def _store_snapshot(
    db_path: Path, which: str, tracks: list[dict], moment: datetime
) -> None:
    key = _META_KEYS[which]
    payload = {
        "date_msk": msk_date(moment),
        "built_at": moment.astimezone(timezone.utc).isoformat(),
        "tracks": tracks,
    }
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(payload, ensure_ascii=False)),
        )


# --- сборка снимков --------------------------------------------------------


async def fetch_world(db_path: Path, limit: int = CHART_LIMIT) -> list[dict]:
    """Мировой чарт Deezer: готовые карточки, резолвить нечего."""
    payload = await catalog.deezer(
        "/chart/0/tracks",
        {"limit": max(limit, 50)},
        db_path,
        ttl=DEEZER_CHART_TTL,
    )
    cards: list[dict] = []
    for raw in payload.get("data") or []:
        if not isinstance(raw, dict):
            continue
        item = catalog.track_item(raw)
        if item.get("id") and item.get("title"):
            cards.append(item)
        if len(cards) >= limit:
            break
    return cards


async def apple_russia_lines(limit: int = RUSSIA_RESOLVE_LIMIT) -> list[str]:
    """Строки «Артист - Название» официального чарта России Apple Music RSS."""
    try:
        async with httpx.AsyncClient(
            timeout=APPLE_TIMEOUT, follow_redirects=True
        ) as client:
            response = await client.get(APPLE_RUSSIA_URL)
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Apple chart unavailable: {exc}") from exc
    except ValueError as exc:
        raise RuntimeError("Apple chart returned non-JSON") from exc
    results = ((payload or {}).get("feed") or {}).get("results") or []
    lines: list[str] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        artist = str(item.get("artistName") or "").strip()
        title = str(item.get("name") or "").strip()
        if artist and title:
            lines.append(f"{artist} - {title}")
        if len(lines) >= limit:
            break
    return lines


async def _resolve_chart_lines(
    db_path: Path, lines: list[str], limit: int
) -> list[dict]:
    """Резолв строк чарта в Deezer: один `/search` на строку, concurrency 6.

    Матчинг — тот же `importer._score`, что у импорта: не нашли уверенного
    совпадения — пропускаем трек, порядок чарта сохраняем.
    """
    parsed = importer.parse_text("\n".join(lines))
    if not parsed:
        return []
    semaphore = asyncio.Semaphore(6)

    async def one(line) -> dict | None:
        query = f"{line.artist} {line.title}"
        async with semaphore:
            try:
                payload = await catalog.deezer(
                    "/search",
                    {"q": query, "limit": 5},
                    db_path,
                    ttl=DEEZER_SEARCH_TTL,
                )
            except catalog.CatalogError:
                return None
        candidates = [
            catalog.track_item(raw)
            for raw in payload.get("data") or []
            if isinstance(raw, dict)
        ]
        best: dict | None = None
        best_score = -1
        for candidate in candidates:
            score = importer._score(candidate, line)
            if score > best_score:
                best, best_score = candidate, score
        return best

    results = await asyncio.gather(*(one(line) for line in parsed))
    cards: list[dict] = []
    seen_ids: set[str] = set()
    seen_keys: set = set()
    for item in results:
        if not item:
            continue
        track_id = str(item.get("id") or "")
        if not track_id or track_id in seen_ids:
            continue
        key = (str(item.get("artist") or "").casefold(), str(item.get("title") or "").casefold())
        if key in seen_keys:
            continue
        seen_ids.add(track_id)
        seen_keys.add(key)
        cards.append(dict(item))
        if len(cards) >= limit:
            break
    return cards


async def fetch_russia(
    db_path: Path,
    limit: int = CHART_LIMIT,
    resolve_limit: int = RUSSIA_RESOLVE_LIMIT,
) -> list[dict]:
    """Чарт России: Apple RSS даёт строки, ищем их в Deezer и берём уверенные."""
    lines = await apple_russia_lines(limit=resolve_limit)
    if not lines:
        return []
    return await _resolve_chart_lines(db_path, lines, limit)


async def _refresh_one(db_path: Path, which: str, moment: datetime) -> bool:
    if which == "world":
        tracks = await fetch_world(db_path)
    else:
        tracks = await fetch_russia(db_path)
    if not tracks:
        return False
    _store_snapshot(db_path, which, tracks, moment)
    return True


async def refresh_charts(db_path: Path, *, now: datetime | None = None) -> int:
    """Пересобирает оба снимка; ошибка/пустота одного не затирает его старый."""
    moment = now or datetime.now(timezone.utc)
    refreshed = 0
    for which in ("world", "russia"):
        try:
            if await _refresh_one(db_path, which, moment):
                refreshed += 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — один упавший источник не валит второй
            log.warning("чарт %s не обновлён: %s", which, type(exc).__name__)
    return refreshed


async def ensure_charts_fresh(db_path: Path, *, now: datetime | None = None) -> int:
    """Догоняет пропущенный день: обновляет только снимки не за сегодня МСК."""
    moment = now or datetime.now(timezone.utc)
    today = msk_date(moment)
    refreshed = 0
    for which in ("world", "russia"):
        if snapshot_date(db_path, which) == today:
            continue
        try:
            if await _refresh_one(db_path, which, moment):
                refreshed += 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("чарт %s не обновлён на старте: %s", which, type(exc).__name__)
    return refreshed


async def charts_loop(db_path: Path) -> None:
    """Фон: догнать текущий день при старте, дальше — ровно в 00:00 МСК."""
    while True:
        try:
            await ensure_charts_fresh(db_path)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — фон не должен падать
            log.warning("цикл чартов: прогон не удался: %s", type(exc).__name__)
        now = datetime.now(timezone.utc)
        delay = (next_midnight_msk(now) - now).total_seconds()
        # Сбой проверки не должен крутить цикл без сна; минимум секунда.
        try:
            await asyncio.sleep(max(1.0, delay))
        except asyncio.CancelledError:
            raise
