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

from . import catalog, importer, yandex
from .db import connect

log = logging.getLogger("dmu.charts")

# Москва — фиксированный UTC+3 без перехода на летнее время.
MSK = timezone(timedelta(hours=3))
WORLD_KEY = "chart_world"
RUSSIA_KEY = "chart_russia"
_META_KEYS = {"world": WORLD_KEY, "russia": RUSSIA_KEY}

CHART_LIMIT = 30
# Сколько строк Яндекса резолвим: чарт отдаёт 100, нам нужно 30 совпадений,
# поэтому берём запас — часть треков в Deezer не найдётся.
RUSSIA_RESOLVE_LIMIT = 100
DEEZER_CHART_TTL = 3600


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


async def fetch_russia(
    db_path: Path,
    limit: int = CHART_LIMIT,
    resolve_limit: int = RUSSIA_RESOLVE_LIMIT,
) -> list[dict]:
    """Чарт России: Яндекс даёт строки, ищем их в Deezer и берём уверенные.

    Матчинг — тот же, что у импорта (`importer.resolve`/`_score`): не нашли
    или нашли только «похожее» — пропускаем трек, порядок Яндекса сохраняем.
    """
    lines = await yandex.chart_tracks(limit=resolve_limit)
    if not lines:
        return []
    parsed = importer.parse_text("\n".join(lines))
    if not parsed:
        return []
    resolved = await importer.resolve(db_path, parsed)
    cards: list[dict] = []
    seen: set[str] = set()
    for entry in resolved:
        if not entry.get("matched"):
            continue
        track = entry.get("track") or {}
        track_id = str(track.get("id") or "")
        if not track_id or track_id in seen:
            continue
        # `catalog.search` уже отдаёт карточки в форме `track_item` (artist — строка).
        item = dict(track)
        if not item.get("id") or not item.get("title"):
            continue
        seen.add(track_id)
        cards.append(item)
        if len(cards) >= limit:
            break
    return cards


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
