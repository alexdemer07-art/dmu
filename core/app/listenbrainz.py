"""Чужая похожесть: похожие артисты из ListenBrainz, имена — через MusicBrainz.

Свою модель похожести не строим: у ListenBrainz уже есть «этих артистов слушают
вместе», бесплатно и без ключа. Наша работа — перевести имя артиста в их
идентификатор, спросить похожих и запомнить ответ.

Правила, за которые этот модуль отвечает:

- **Никогда не бросать исключение наружу.** ListenBrainz и MusicBrainz — чужие
  сервисы; их падение означает «похожих нет», а не «волна сломалась».
- **MusicBrainz не чаще одного запроса в секунду** (их условие). Частота живёт
  в `MIN_INTERVAL`, тесты подменяют `_wait`, поэтому прогон не спит.
- **Отрицательный ответ тоже кэшируется.** «Артиста нет в MusicBrainz» — это
  ответ, и второй раз искать его незачем.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

import httpx

from . import catalog
from .db import connect

log = logging.getLogger("dmu.listenbrainz")

MUSICBRAINZ = "https://musicbrainz.org/ws/2"
LISTENBRAINZ = "https://labs.api.listenbrainz.org"

# MusicBrainz требует представиться: без User-Agent они отвечают отказом.
USER_AGENT = "Dmu/0.1 ( https://music.demerdxbx.ru )"
TIMEOUT_SECONDS = 10.0

# Алгоритм ListenBrainz: девять тысяч дней истории (то есть «вся»), окно сессии
# пять минут. Чем больше окно данных, тем устойчивее соседи у редких артистов.
ALGORITHM = (
    "session_based_days_9000_session_300_contribution_5_threshold_15_limit_50_skip_30"
)

# Имя ищется один раз и живёт практически вечно: артист не переименовывается
# каждую неделю. Десять лет — это «навсегда» без отдельной таблицы.
MBID_TTL = 10 * 365 * 24 * 3600
# Похожие меняются, но медленно: сутки — разумная цена за свежесть.
SIMILAR_TTL = 24 * 3600

# Пауза между запросами к MusicBrainz. Тесты ставят 0 и подменяют `_wait`.
MIN_INTERVAL = 1.0

# Метки жанров: до десяти на артиста, дальше идут совсем редкие.
MAX_TAGS = 10
# Жанры из отдельного списка MusicBrainz (`inc=genres`): это уже не свободные
# теги, а курируемые жанры. Берём чуть больше, чем меток: они чище.
MAX_GENRES = 15
# Жанры артиста меняются крайне медленно: кэш живёт три месяца.
GENRE_CACHE_TTL = 90 * 24 * 3600
# Фоновый добор: пачка артистов за прогон и пауза между прогонами. Первый запуск
# отложен, чтобы старт сервиса не воевал с первым запросом человека.
TAGS_BATCH = 10
TAGS_FIRST_DELAY = 120.0
TAGS_INTERVAL = 60.0

_last_call = 0.0
_gate = asyncio.Lock()


async def _wait(seconds: float) -> None:
    """Единственная точка сна: тесты подменяют её, а не спят по-настоящему."""
    if seconds > 0:
        await asyncio.sleep(seconds)


async def _throttle() -> None:
    """Держит не больше одного запроса в `MIN_INTERVAL` секунд на процесс."""
    global _last_call
    async with _gate:
        now = time.monotonic()
        pause = MIN_INTERVAL - (now - _last_call)
        if pause > 0:
            await _wait(pause)
        _last_call = time.monotonic()


async def _get_json(url: str, params: dict[str, Any]) -> Any | None:
    """Ответ как есть: MusicBrainz отдаёт объект, ListenBrainz — голый список.

    `None` означает «не спрашивай больше прямо сейчас»: сеть, отказ или мусор
    вместо JSON. Вызывающий сам решает, что из этого следует.

    Частота здесь не ограничивается: это политика конкретного сервиса, и живёт
    она в вызывающем коде — иначе её не видно в тестах, которые подменяют HTTP.
    """
    try:
        async with httpx.AsyncClient(
            timeout=TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT}
        ) as client:
            response = await client.get(url, params=params)
            if response.status_code != 200:
                log.info("listenbrainz: %s ответил %s", url, response.status_code)
                return None
            return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.info("listenbrainz: %s недоступен: %s", url, type(exc).__name__)
        return None


def _norm(text: Any) -> str:
    """Сравнение имён: регистр, пунктуация и лишние пробелы не в счёт."""
    flat = re.sub(r"[^\w\s]", "", str(text or "").casefold(), flags=re.UNICODE)
    return " ".join(flat.split())


def _cache_key(*parts: str) -> str:
    return "lb:" + ":".join(parts)


async def artist_mbid(db_path: Path, name: str) -> str | None:
    """Имя артиста → идентификатор MusicBrainz. `None` — артиста там нет.

    Кэшируем и промах: иначе каждый заход в волну заново дёргал бы MusicBrainz
    по артистам, которых он не знает, — а он и так отвечает раз в секунду.
    """
    name = (name or "").strip()
    if not name:
        return None

    key = _cache_key("mbid", _norm(name))
    cached = catalog.cache_get(db_path, key, ttl=MBID_TTL)
    if cached is not None:
        value = cached.get("mbid")
        return str(value) if value else None

    # MusicBrainz просит не чаще раза в секунду — ждём здесь, до запроса.
    await _throttle()
    payload = await _get_json(
        f"{MUSICBRAINZ}/artist",
        {"query": f'artist:"{name}"', "fmt": "json", "limit": 3},
    )
    if not isinstance(payload, dict):
        return None  # сбой не кэшируем: в следующий раз попробуем снова

    found = _best_artist(payload.get("artists") or [], name)
    catalog.cache_put(db_path, key, {"mbid": found["id"] if found else None})
    return found["id"] if found else None


def _best_artist(candidates: list[Any], name: str) -> dict | None:
    """Выбирает совпадение, а не «первое, что нашлось».

    Точное совпадение имени — лучший признак. Если его нет, берём верхнюю
    строку только при почти максимальной уверенности MusicBrainz: два «Кино» в
    мире существуют, и чужие метки хуже, чем никаких.
    """
    target = _norm(name)
    best: dict | None = None
    for item in candidates:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if _norm(item.get("name")) == target:
            return item
        if best is None:
            best = item
    if best is not None and int(best.get("score") or 0) >= 95:
        return best
    return None


async def similar_artists(db_path: Path, name: str, limit: int = 5) -> list[dict]:
    """Похожие артисты по имени: `[{id, name, score}]`, сильные первыми.

    Оценка ListenBrainz — целое число «насколько сильно их слушают вместе».
    Пересчёт в 0..1 делает `wave.py`: модуль отдаёт то, что сказал источник.
    """
    limit = max(1, int(limit))
    mbid = await artist_mbid(db_path, name)
    if not mbid:
        return []

    key = _cache_key("similar", mbid)
    cached = catalog.cache_get(db_path, key, ttl=SIMILAR_TTL)
    if cached is not None:
        items = cached.get("items") or []
        return [item for item in items if isinstance(item, dict)][:limit]

    payload = await _get_json(
        f"{LISTENBRAINZ}/similar-artists/json",
        {"artist_mbids": mbid, "algorithm": ALGORITHM},
    )
    if payload is None:
        return []

    # `/json` отдаёт голый список, но пусть модуль переживёт и конверт.
    raw = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(raw, list):
        return []

    items: list[dict] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        artist_id = str(entry.get("artist_mbid") or "")
        artist_name = str(entry.get("name") or "")
        if not artist_id or artist_id == mbid or artist_id in seen:
            continue
        seen.add(artist_id)
        items.append(
            {
                "id": artist_id,
                "name": artist_name,
                "score": int(entry.get("score") or 0),
                "comment": entry.get("comment") or "",
            }
        )

    items.sort(key=lambda item: (-item["score"], item["name"]))
    catalog.cache_put(db_path, key, {"items": items})
    return items[:limit]


# --- метки жанров ----------------------------------------------------------


def _load_tags(raw: Any) -> list[str]:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [str(name) for name in data] if isinstance(data, list) else []


def read_tags(db_path: Path, artist_id: str) -> list[str]:
    """Метки, уже лежащие в базе. Пусто — значит, ещё не спрашивали."""
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT tags FROM artist_tags WHERE artist_id = ?", (artist_id,)
        ).fetchone()
    return _load_tags(row["tags"]) if row is not None else []


def _store_tags(db_path: Path, artist_id: str, tags: list[str]) -> None:
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO artist_tags(artist_id, tags) VALUES(?, ?) "
            "ON CONFLICT(artist_id) DO UPDATE SET tags = excluded.tags, "
            "fetched_at = datetime('now')",
            (artist_id, json.dumps(tags, ensure_ascii=False)),
        )


async def artist_tags(db_path: Path, artist_id: str, name: str) -> list[str]:
    """Метки артиста из MusicBrainz, с запоминанием ответа.

    Пустой список — тоже ответ, и он запоминается: у нишевого артиста жанра
    просто нет, а второй раз ходить за этим незачем. А вот сбой сети не
    запоминается никогда — иначе один таймаут навсегда оставил бы артиста без
    меток.
    """
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT tags FROM artist_tags WHERE artist_id = ?", (artist_id,)
        ).fetchone()
    if row is not None:
        return _load_tags(row["tags"])

    mbid = await artist_mbid(db_path, name)
    if not mbid:
        _store_tags(db_path, artist_id, [])
        return []

    await _throttle()
    payload = await _get_json(
        f"{MUSICBRAINZ}/artist/{mbid}", {"inc": "tags", "fmt": "json"}
    )
    if not isinstance(payload, dict):
        return []  # сбой: не запоминаем, попробуем в следующий раз

    raw = [entry for entry in (payload.get("tags") or []) if isinstance(entry, dict)]
    raw.sort(key=lambda entry: -int(entry.get("count") or 0))
    tags = [str(entry["name"]) for entry in raw[:MAX_TAGS] if entry.get("name")]
    _store_tags(db_path, artist_id, tags)
    return tags


def _genre_items(cached: dict | None) -> list[str] | None:
    if cached is None:
        return None
    items = cached.get("items") or []
    return [str(item) for item in items if isinstance(item, str)]


def cached_artist_genres(db_path: Path, name: str) -> list[str] | None:
    """Жанры MusicBrainz, если они уже в кэше. Без сети и без ожидания.

    Нужны волне: она не должна ждать медленный MusicBrainz. `None` — в кэше
    ещё нет ответа (или неизвестен MBID), `[]` — честный «жанров нет».
    """
    name = (name or "").strip()
    if not name:
        return None

    mbid_cached = catalog.cache_get(
        db_path, _cache_key("mbid", _norm(name)), ttl=MBID_TTL
    )
    if mbid_cached is None:
        return None
    mbid = mbid_cached.get("mbid")
    if not mbid:
        return []

    cached = catalog.cache_get(
        db_path, _cache_key("genres", str(mbid)), ttl=GENRE_CACHE_TTL
    )
    return _genre_items(cached)


async def artist_genres(db_path: Path, name: str) -> list[str] | None:
    """Жанры артиста из курируемого списка MusicBrainz (`inc=genres`).

    Возвращает `None` при сбое сети/ответа — сбой не кэшируется, чтобы
    попробовать снова. Пустой список — валидный ответ («жанров нет») и тоже
    запоминается: у нишевого артиста второго запроса не будет.
    """
    name = (name or "").strip()
    if not name:
        return None

    mbid = await artist_mbid(db_path, name)
    if not mbid:
        return []

    key = _cache_key("genres", mbid)
    cached = catalog.cache_get(db_path, key, ttl=GENRE_CACHE_TTL)
    if cached is not None:
        return _genre_items(cached) or []

    await _throttle()
    payload = await _get_json(
        f"{MUSICBRAINZ}/artist/{mbid}", {"inc": "genres", "fmt": "json"}
    )
    if not isinstance(payload, dict):
        return None

    raw = [entry for entry in (payload.get("genres") or []) if isinstance(entry, dict)]
    raw.sort(key=lambda entry: -int(entry.get("count") or 0))
    items = [
        str(entry["name"])
        for entry in raw[:MAX_GENRES]
        if entry.get("name")
    ]
    catalog.cache_put(db_path, key, {"items": items})
    return items


async def resolve_missing(db_path: Path, limit: int = TAGS_BATCH) -> int:
    """Добирает метки артистам, у которых их ещё нет. Возвращает, скольким успели.

    Порядок — по любви: сначала те, кого человек лайкал чаще. Нишевый артист с
    одним лайком подождёт, а топ-10 библиотеки получит метки в первую минуту.
    """
    with connect(db_path) as conn:
        rows = list(
            conn.execute(
                """
                SELECT a.id, a.name
                  FROM artists a
                  LEFT JOIN artist_tags t ON t.artist_id = a.id
                 WHERE t.artist_id IS NULL
                 ORDER BY (
                     SELECT COUNT(*) FROM likes l
                       JOIN tracks tr ON tr.id = l.track_id
                      WHERE tr.artist_id = a.id
                 ) DESC, a.created_at
                 LIMIT ?
                """,
                (max(1, int(limit)),),
            )
        )

    for row in rows:
        try:
            await artist_tags(db_path, row["id"], row["name"])
        except Exception as exc:  # noqa: BLE001 — один артист не рушит прогон
            log.warning("метки: %s не получены: %s", row["id"], type(exc).__name__)

    return len(rows)


async def tags_loop(
    db_path: Path,
    *,
    first_delay: float = TAGS_FIRST_DELAY,
    interval: float = TAGS_INTERVAL,
    batch: int = TAGS_BATCH,
) -> None:
    """Фоновый добор меток. Отменяется штатно, исключения не глушит молча."""
    await _wait(first_delay)
    while True:
        try:
            done = await resolve_missing(db_path, batch)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — фон не должен падать от одного сбоя
            log.warning("метки: прогон не удался: %s", type(exc).__name__)
            done = 0
        # Пустой прогон — значит, всё, что могли, добрали: ждём вдвое дольше.
        await _wait(interval if done else interval * 2)


__all__ = [
    "ALGORITHM",
    "GENRE_CACHE_TTL",
    "MAX_GENRES",
    "MAX_TAGS",
    "MIN_INTERVAL",
    "MUSICBRAINZ",
    "SIMILAR_TTL",
    "TAGS_BATCH",
    "TAGS_FIRST_DELAY",
    "TAGS_INTERVAL",
    "artist_genres",
    "artist_mbid",
    "artist_tags",
    "cached_artist_genres",
    "read_tags",
    "resolve_missing",
    "similar_artists",
    "tags_loop",
]
