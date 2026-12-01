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
import logging
import re
import time
from pathlib import Path
from typing import Any

import httpx

from . import catalog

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


__all__ = [
    "ALGORITHM",
    "MIN_INTERVAL",
    "MUSICBRAINZ",
    "SIMILAR_TTL",
    "artist_mbid",
    "similar_artists",
]
