"""Подкасты: каталог Apple Podcasts, RSS-ленты, избранное и прогресс.

Отдельная от музыки область: свои таблицы (`podcast_*`), свои ручки и никакого
участия в лайках/волне/статистике треков. Сеть здесь только для каталога и
RSS; звук отдаёт `routes/podcasts.py` транзитом, на диск ничего не пишется.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import socket
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

import httpx

from .db import connect
from .podcast_rss import (
    PodcastRssError,
    is_russian_feed,
    parse_feed,
)

logger = logging.getLogger("dmu.podcasts")

APPLE_SEARCH_URL = "https://itunes.apple.com/search"
APPLE_LOOKUP_URL = "https://itunes.apple.com/lookup"
APPLE_CHARTS_URL = "https://rss.marketingtools.apple.com/api/v2/ru/podcasts/top/{limit}/podcasts.json"

CACHE_TTL_SEARCH = 10 * 60
CACHE_TTL_CHARTS = 6 * 3600
CACHE_TTL_LOOKUP = 7 * 24 * 3600
CACHE_TTL_GENRE = 6 * 3600
FEED_STALE_SECONDS = 3600
# Ленты больших шоу (сотни выпусков с длинными описаниями) легко переваливают
# за прежние 5 МБ; качаем потоково с жёстким потолком и разбираем без полного
# дерева XML в памяти (см. podcast_rss.parse_feed).
MAX_FEED_BYTES = 32 * 1024 * 1024
MAX_EPISODES_PER_PAGE = 500
MAX_FEED_REDIRECTS = 3
FEED_TIMEOUT_SECONDS = 12.0

# Лимит Apple считается по IP: полки из нескольких жанровых запросов не должны
# улетать веером. Тесты выключают паузу, подменяя константу нулём.
APPLE_MIN_INTERVAL_SECONDS = 1.5
TIMEOUT_SECONDS = 12.0
MAX_CONCURRENT_REQUESTS = 2

# Жанровые полки: ключ, заголовок, термины поиска, genreIds Apple и слова для
# фильтра по жанрам ответа. Термин — одно слово жанра без «подкасты»: запрос
# «подкасты новости» Apple режет AND-ом по словам до единиц, а одиночный
# жанровый термин даёт полсотни. genreIds сняты с живого RU-каталога (поиск и
# топ-100): Новости 1489, История 1487, Тру-крайм 1488, Общество и культура
# 1324, Юмор 1303, Бизнес 1321, Образование 1304, Здоровье и фитнес 1512.
GENRE_SHELVES = (
    ("news", "Новости", ("новости",), ("1489", "1526", "1528", "1530", "1531"), ("новост",)),
    ("history", "История", ("история",), ("1487",), ("истор",)),
    ("true_crime", "Тру-крайм", ("тру крайм", "криминал"), ("1488",), ("тру-крайм",)),
    ("humor", "Юмор", ("юмор",), ("1303", "1495", "1496", "1497"), ("юмор", "комед", "стендап")),
    ("culture", "Общество и культура", ("культура",), ("1324",), ("обществ", "культур")),
    ("business", "Бизнес", ("бизнес",), ("1321", "1318"), ("бизнес", "предпринимат")),
    ("education", "Образование", ("образование",), ("1304", "1533"), ("образован", "наук")),
    ("health", "Здоровье", ("здоровье",), ("1512", "1517"), ("здоров",)),
)

_clients: dict[object, httpx.AsyncClient] = {}
_stream_clients: dict[object, httpx.AsyncClient] = {}
_semaphores: dict[object, asyncio.Semaphore] = {}
_rate_state: dict[object, tuple[asyncio.Lock, list[float]]] = {}


class PodcastError(Exception):
    """Каталог/лента подкастов недоступны или ответили ошибкой."""


class PodcastNotFound(PodcastError):
    """Шоу или выпуск не найден в базе."""


def _shared_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False)
        _clients[loop] = client
    return client


def _stream_client() -> httpx.AsyncClient:
    """Клиент для длинных аудиопотоков: чтение без таймаута."""
    loop = asyncio.get_running_loop()
    client = _stream_clients.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, read=None),
            follow_redirects=False,
        )
        _stream_clients[loop] = client
    return client


def _semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    semaphore = _semaphores.get(loop)
    if semaphore is None:
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
        _semaphores[loop] = semaphore
    return semaphore


def _rate_gate() -> tuple[asyncio.Lock, list[float]]:
    loop = asyncio.get_running_loop()
    state = _rate_state.get(loop)
    if state is None:
        state = (asyncio.Lock(), [0.0])
        _rate_state[loop] = state
    return state


async def aclose() -> None:
    """Закрыть общие HTTP-клиенты этого event loop (остановка приложения)."""
    loop = asyncio.get_running_loop()
    client = _clients.pop(loop, None)
    stream_client = _stream_clients.pop(loop, None)
    _semaphores.pop(loop, None)
    _rate_state.pop(loop, None)
    if client is not None and not client.is_closed:
        await client.aclose()
    if stream_client is not None and not stream_client.is_closed:
        await stream_client.aclose()


async def _fetch_json(url: str, params: dict[str, Any] | None = None) -> dict:
    """Один JSON-запрос к Apple с лимитом частоты.

    URL здесь захардкоженные константы, поэтому редиректы разрешаем: общий
    клиент ленты/аудио ходит без них ради SSRF-проверок, но Apple на старый
    хост чартов отвечает 301 — без follow_redirects главная подкастов падала
    целиком (raise_for_status на 301 → HTTPStatusError).
    """
    if APPLE_MIN_INTERVAL_SECONDS > 0:
        lock, stamp = _rate_gate()
        async with lock:
            delay = stamp[0] + APPLE_MIN_INTERVAL_SECONDS - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            stamp[0] = time.monotonic()
    try:
        async with _semaphore():
            response = await _shared_client().get(
                url, params=params, follow_redirects=True
            )
        if response.is_error:
            raise PodcastError(f"Apple unavailable: HTTP {response.status_code}")
        payload = response.json()
    except PodcastError:
        raise
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code if exc.response is not None else "?"
        raise PodcastError(f"Apple unavailable: HTTP {status}") from exc
    except httpx.HTTPError as exc:
        raise PodcastError(f"Apple unavailable: {type(exc).__name__}") from exc
    except ValueError as exc:
        raise PodcastError("Apple вернул не JSON") from exc
    if not isinstance(payload, dict):
        raise PodcastError("Apple вернул неожиданный ответ")
    return payload


def _cache_key(prefix: str, *parts: Any) -> str:
    tail = urlencode([(str(i), str(part)) for i, part in enumerate(parts)])
    return f"podcasts:{prefix}?{tail}"


def _cache_get(db_path: Path, key: str, ttl: int | None = None) -> dict | None:
    with connect(db_path) as conn:
        if ttl is None:
            row = conn.execute(
                "SELECT payload FROM catalog_cache WHERE key = ?", (key,)
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT payload FROM catalog_cache "
                "WHERE key = ? AND fetched_at > datetime('now', ?)",
                (key, f"-{int(ttl)} seconds"),
            ).fetchone()
    if row is None:
        return None
    try:
        payload = json.loads(row["payload"])
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _cache_put(db_path: Path, key: str, payload: dict) -> None:
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO catalog_cache(key, payload, fetched_at) "
            "VALUES(?, ?, datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET payload = excluded.payload, "
            "fetched_at = excluded.fetched_at",
            (key, json.dumps(payload, ensure_ascii=False)),
        )


async def _apple_json(
    db_path: Path,
    key: str,
    url: str,
    params: dict[str, Any] | None,
    *,
    ttl: int,
) -> dict:
    cached = _cache_get(db_path, key, ttl)
    if cached is not None:
        return cached
    try:
        payload = await _fetch_json(url, params)
    except PodcastError as exc:
        stale = _cache_get(db_path, key)
        if stale is not None:
            logger.warning("Apple недоступен, отдаю кэш подкастов (%s)", type(exc).__name__)
            return stale
        raise
    _cache_put(db_path, key, payload)
    return payload


# --- нормализация ответов Apple ------------------------------------------------


def show_id_for(apple_id: str) -> str:
    return f"pd_{apple_id}"


def _apple_genres(raw: dict) -> list[str]:
    names: list[str] = []
    genres = raw.get("genres")
    if isinstance(genres, list):
        for item in genres:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
            else:
                name = str(item or "").strip()
            if name and name not in names:
                names.append(name)
    primary = str(raw.get("primaryGenreName") or "").strip()
    if primary and primary not in names:
        names.insert(0, primary)
    return names


def apple_show_item(raw: dict) -> dict | None:
    """Карточка шоу из ответа Apple Search/Lookup/чарта → наш плоский вид."""
    if not isinstance(raw, dict):
        return None
    raw_id = raw.get("collectionId") or raw.get("trackId") or raw.get("id")
    if raw_id is None:
        return None
    apple_id = str(raw_id).strip()
    if not apple_id:
        return None
    title = str(
        raw.get("collectionName") or raw.get("trackName") or raw.get("name") or ""
    ).strip()
    if not title:
        return None
    cover = (
        raw.get("artworkUrl600")
        or raw.get("artworkUrl100")
        or raw.get("artworkUrl60")
    )
    if isinstance(cover, str):
        cover = cover.strip() or None
    else:
        cover = None
    feed_url = raw.get("feedUrl")
    if isinstance(feed_url, str):
        feed_url = feed_url.strip() or None
    else:
        feed_url = None
    return {
        "id": show_id_for(apple_id),
        "apple_id": apple_id,
        "title": title,
        "author": str(raw.get("artistName") or "").strip() or None,
        "cover_url": cover,
        "genres": _apple_genres(raw),
        "feed_url": feed_url,
    }


def upsert_shows(conn: sqlite3.Connection, shows: list[dict]) -> None:
    """Сохранить метаданные шоу из Apple, не затирая уже скачанные поля ленты.

    Один feedUrl Apple может отдать под разными collectionId: `ON CONFLICT(id)`
    второй уникальный индекс не покрывает, поэтому дубль по feedUrl ловим
    построчно и пропускаем — полка не должна падать из-за одного дубля.
    """
    for show in shows:
        try:
            conn.execute(
                """
                INSERT INTO podcast_shows(id, apple_id, title, author, cover_url, genres, feed_url)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    apple_id = COALESCE(excluded.apple_id, podcast_shows.apple_id),
                    title = excluded.title,
                    author = COALESCE(excluded.author, podcast_shows.author),
                    cover_url = COALESCE(excluded.cover_url, podcast_shows.cover_url),
                    genres = COALESCE(excluded.genres, podcast_shows.genres),
                    feed_url = COALESCE(podcast_shows.feed_url, excluded.feed_url)
                """,
                (
                    show["id"],
                    show.get("apple_id"),
                    show["title"],
                    show.get("author"),
                    show.get("cover_url"),
                    json.dumps(show.get("genres") or [], ensure_ascii=False),
                    show.get("feed_url"),
                ),
            )
        except sqlite3.IntegrityError:
            logger.warning(
                "подкаст %s не сохранился (дубль feed_url), пропускаю", show["id"]
            )


def _persist_apple_items(db_path: Path, items: list[dict]) -> list[dict]:
    shows = [item for item in (apple_show_item(raw) for raw in items) if item is not None]
    if not shows:
        return shows
    with connect(db_path) as conn:
        # Канонизация по feedUrl: если лента уже сохранена под другим id,
        # ведём дубль на существующую строку, а не плодим фантомный id.
        by_feed: dict[str, tuple[str, str | None]] = {}
        for row in conn.execute(
            "SELECT id, apple_id, feed_url FROM podcast_shows WHERE feed_url IS NOT NULL"
        ):
            by_feed[row["feed_url"]] = (row["id"], row["apple_id"])

        deduped: list[dict] = []
        seen_ids: set[str] = set()
        seen_feeds: set[str] = set()
        for show in shows:
            feed_url = show.get("feed_url")
            if feed_url and feed_url in by_feed:
                existing_id, existing_apple_id = by_feed[feed_url]
                show = {**show, "id": existing_id, "apple_id": existing_apple_id}
            if show["id"] in seen_ids:
                continue
            if feed_url and feed_url in seen_feeds:
                continue
            seen_ids.add(show["id"])
            if feed_url:
                seen_feeds.add(feed_url)
            deduped.append(show)
        upsert_shows(conn, deduped)
    return deduped


def _show_card(row: sqlite3.Row | dict, *, is_favorite: bool = False) -> dict:
    row = dict(row)
    try:
        genres = json.loads(row.get("genres") or "[]")
    except ValueError:
        genres = []
    if not isinstance(genres, list):
        genres = []
    return {
        "id": row["id"],
        "title": row["title"],
        "author": row.get("author"),
        "description": row.get("description"),
        "cover_url": row.get("cover_url"),
        "genres": genres,
        "is_favorite": bool(is_favorite),
    }


# --- Apple-каталог --------------------------------------------------------------


async def search_directory(db_path: Path, query: str, limit: int = 25) -> dict:
    """Поиск по русскому каталогу Apple; ответ кэшируется, шоу — upsert."""
    term = query.strip()
    if not term:
        raise PodcastError("пустой поисковый запрос")
    bounded = max(1, min(int(limit), 50))
    key = _cache_key("search", term.casefold(), bounded)
    payload = await _apple_json(
        db_path,
        key,
        APPLE_SEARCH_URL,
        {
            "term": term,
            "media": "podcast",
            "entity": "podcast",
            "country": "ru",
            "lang": "ru",
            "limit": bounded,
        },
        ttl=CACHE_TTL_SEARCH,
    )
    results = payload.get("results")
    if not isinstance(results, list):
        raise PodcastError("Apple вернул поиск без results")
    shows = _persist_apple_items(db_path, results)
    return {"status": "ok", "query": term, "shows": shows[:bounded]}


async def chart_ru(db_path: Path, limit: int = 25) -> list[dict]:
    """«Топ России» из Apple Marketing Tools RSS; шоу сохраняются без ленты."""
    bounded = max(1, min(int(limit), 100))
    key = _cache_key("chart_ru", bounded)
    payload = await _apple_json(
        db_path,
        key,
        APPLE_CHARTS_URL.format(limit=bounded),
        None,
        ttl=CACHE_TTL_CHARTS,
    )
    feed = payload.get("feed")
    results = feed.get("results") if isinstance(feed, dict) else None
    if not isinstance(results, list):
        raise PodcastError("Apple вернул чарт без results")
    shows = _persist_apple_items(db_path, results)
    return shows[:bounded]


async def lookup_feed(db_path: Path, apple_id: str) -> tuple[dict, str | None]:
    """Добрать `feed_url` (и метаданные) по Apple id; кэш 7 дней."""
    raw_id = str(apple_id).strip()
    if not raw_id:
        raise PodcastError("пустой apple id")
    key = _cache_key("lookup", raw_id)
    payload = await _apple_json(
        db_path,
        key,
        APPLE_LOOKUP_URL,
        {"id": raw_id, "country": "ru"},
        ttl=CACHE_TTL_LOOKUP,
    )
    results = payload.get("results")
    if not isinstance(results, list) or not results:
        raise PodcastError(f"Apple не нашёл подкаст {raw_id}")
    item = apple_show_item(results[0])
    if item is None:
        raise PodcastError(f"Apple не вернул подкаст {raw_id}")
    with connect(db_path) as conn:
        upsert_shows(conn, [item])
    return item, item.get("feed_url")


def _genre_filter_matches(
    shows: list[dict],
    raw_results: list[dict],
    words: tuple[str, ...],
    genre_ids: tuple[str, ...] = (),
) -> list[dict]:
    """Оставить шоу жанра полки (genreId ИЛИ слово в жанрах); не угадали — все.

    Шоу дедуплицируются по id: одна полка может идти несколькими терминами, и
    то же шоу способно всплыть в обоих. Соответствие шоу↔raw строится по id,
    а не zip-ом: `_persist_apple_items` пропускает битые ответы, и zip тогда
    съезжает.
    """
    wanted_ids = {str(genre_id) for genre_id in genre_ids}
    raw_by_show: dict[str, dict] = {}
    for raw in raw_results:
        item = apple_show_item(raw)
        if item is not None:
            raw_by_show.setdefault(item["id"], raw)

    deduped: list[dict] = []
    seen: set[str] = set()
    for show in shows:
        if show["id"] not in seen:
            seen.add(show["id"])
            deduped.append(show)

    matched: list[dict] = []
    for show in deduped:
        raw = raw_by_show.get(show["id"], {})
        raw_ids = {str(genre_id) for genre_id in raw.get("genreIds") or []}
        haystack = " ".join(
            [*show.get("genres", []), str(raw.get("primaryGenreName") or "")]
        ).casefold()
        if (wanted_ids & raw_ids) or any(word in haystack for word in words):
            matched.append(show)
    return matched or deduped


async def genre_shelf(
    db_path: Path,
    key: str,
    title: str,
    terms: tuple[str, ...],
    genre_ids: tuple[str, ...] = (),
    words: tuple[str, ...] = (),
) -> dict:
    limited = 50
    raw_results: list[dict] = []
    for term in terms:
        cache_key = _cache_key("genre", key, term.casefold(), limited)
        payload = await _apple_json(
            db_path,
            cache_key,
            APPLE_SEARCH_URL,
            {
                "term": term,
                "media": "podcast",
                "entity": "podcast",
                "country": "ru",
                "lang": "ru",
                "limit": limited,
            },
            ttl=CACHE_TTL_GENRE,
        )
        results = payload.get("results")
        if not isinstance(results, list):
            raise PodcastError("Apple вернул жанровый поиск без results")
        raw_results.extend(results)
    shows = _persist_apple_items(db_path, raw_results)
    filtered = _genre_filter_matches(shows, raw_results, words, genre_ids)
    return {"key": f"genre:{key}", "title": title, "shows": filtered[:12]}


async def home_shelves(db_path: Path, *, force: bool = False) -> dict:
    """Полки раздела «Подкасты»: Топ России + жанровые полки."""
    if force:
        # Явный refresh: кэш чартов и жанров перезапишется ниже обычными запросами,
        # но старые ключи должны промахнуться, поэтому просто удаляем их.
        with connect(db_path) as conn:
            conn.execute("DELETE FROM catalog_cache WHERE key LIKE 'podcasts:%'")
    shelves: list[dict] = []
    try:
        shelves.append(
            {"key": "top_ru", "title": "Топ России", "shows": await chart_ru(db_path, 25)}
        )
    except PodcastError as exc:
        # Упавший чарт не должен прятать жанры (был баг: старый хост чартов
        # уехал на 301, и падала вся главная подкастов).
        logger.warning("полка «Топ России» не собралась: %s", exc)
    for key, title, terms, genre_ids, words in GENRE_SHELVES:
        try:
            shelves.append(await genre_shelf(db_path, key, title, terms, genre_ids, words))
        except PodcastError as exc:
            # Одна упавшая жанровая полка не должна прятать остальные.
            logger.warning("жанровая полка %s не собралась: %s", key, exc)
    if not any(shelf["shows"] for shelf in shelves):
        raise PodcastError("каталог подкастов недоступен")
    return {"status": "ok", "shelves": shelves}


# --- проверка адресов и загрузка RSS -------------------------------------------


def _is_private_ip(raw: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


async def is_public_host(host: str) -> bool:
    """Хост публичный (не localhost/private/link-local)? DNS-резолв — в потоке."""
    name = (host or "").strip().strip(".").casefold()
    if not name or name == "localhost" or name.endswith(".localhost"):
        return False
    try:
        ipaddress.ip_address(name)
    except ValueError:
        pass
    else:
        return not _is_private_ip(name)
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, name, 443, type=socket.SOCK_STREAM
        )
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        sockaddr = info[4]
        if not sockaddr or _is_private_ip(str(sockaddr[0])):
            return False
    return True


async def validate_public_https_url(url: str) -> str:
    """Только https и публичный хост; иначе `PodcastError`."""
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise PodcastError("некорректный адрес") from exc
    if parts.scheme != "https" or not parts.hostname:
        raise PodcastError("адрес должен быть https")
    if parts.username or parts.password:
        raise PodcastError("адрес с логином не поддерживается")
    if not await is_public_host(parts.hostname):
        raise PodcastError("адрес ведёт на непубличный хост")
    return url


@dataclass(frozen=True)
class FeedResult:
    status: int
    body: bytes | None = None
    etag: str | None = None
    last_modified: str | None = None


async def _fetch_feed(url: str, etag: str | None, modified: str | None) -> FeedResult:
    """Скачать RSS: https-only, ручные редиректы, лимит размера и ETag.

    Тело читается потоково и обрывается сразу за лимитом: большая лента не
    успевает съесть память VPS целиком.
    """
    headers = {"User-Agent": "DMU-Podcasts/1.0"}
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified
    current = url
    for _ in range(MAX_FEED_REDIRECTS + 1):
        await validate_public_https_url(current)
        try:
            async with _semaphore():
                async with _shared_client().stream(
                    "GET", current, headers=headers, follow_redirects=False
                ) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location:
                            raise PodcastError("лента ответила редиректом без адреса")
                        current = urljoin(current, location)
                        continue
                    if response.status_code == 304:
                        return FeedResult(status=304)
                    if response.status_code >= 400:
                        raise PodcastError(
                            f"лента ответила HTTP {response.status_code}"
                        )
                    declared = response.headers.get("content-length")
                    if declared and declared.isdigit() and int(declared) > MAX_FEED_BYTES:
                        raise PodcastError("лента слишком большая")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > MAX_FEED_BYTES:
                            raise PodcastError("лента слишком большая")
                        chunks.append(chunk)
                    return FeedResult(
                        status=response.status_code,
                        body=b"".join(chunks),
                        etag=response.headers.get("etag"),
                        last_modified=response.headers.get("last-modified"),
                    )
        except PodcastError:
            raise
        except httpx.HTTPError as exc:
            raise PodcastError(f"лента недоступна: {type(exc).__name__}") from exc
    raise PodcastError("лента зациклила редиректы")


def _show_row(conn: sqlite3.Connection, show_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM podcast_shows WHERE id = ?", (show_id,)
    ).fetchone()


def _feed_is_stale(row: sqlite3.Row, force: bool) -> bool:
    if force:
        return True
    fetched = row["feed_fetched_at"]
    if not fetched:
        return True
    try:
        moment = datetime.strptime(str(fetched), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            moment = datetime.fromisoformat(str(fetched).replace("Z", "+00:00"))
        except ValueError:
            return True
        if moment.tzinfo is not None:
            moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
        seconds=FEED_STALE_SECONDS
    )
    return moment <= cutoff


def _upsert_episodes(conn: sqlite3.Connection, show_id: str, feed) -> int:
    for episode in feed.episodes:
        conn.execute(
            """
            INSERT INTO podcast_episodes(
                id, show_id, guid, title, description, published_at,
                duration, episode_number, audio_url, mime, size, cover_url
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                guid = COALESCE(excluded.guid, podcast_episodes.guid),
                title = excluded.title,
                description = COALESCE(excluded.description, podcast_episodes.description),
                published_at = COALESCE(excluded.published_at, podcast_episodes.published_at),
                duration = COALESCE(excluded.duration, podcast_episodes.duration),
                episode_number = COALESCE(excluded.episode_number, podcast_episodes.episode_number),
                audio_url = excluded.audio_url,
                mime = COALESCE(excluded.mime, podcast_episodes.mime),
                size = COALESCE(excluded.size, podcast_episodes.size),
                cover_url = COALESCE(excluded.cover_url, podcast_episodes.cover_url)
            """,
            (
                episode.id,
                show_id,
                episode.guid,
                episode.title,
                episode.description,
                episode.published_at,
                episode.duration,
                episode.episode_number,
                episode.audio_url,
                episode.mime,
                episode.size,
                episode.cover_url,
            ),
        )
    return len(feed.episodes)


async def refresh_show(db_path: Path, show_id: str, *, force: bool = False) -> dict:
    """Обновить RSS шоу (если устарела/force) и вернуть сводку без исключения.

    Ошибка сети/парсинга не удаляет старые выпуски: пишем `last_error` и
    возвращаем `error`, чтобы вызывающий сам решил, есть ли чем ответить.
    """
    with connect(db_path) as conn:
        row = _show_row(conn, show_id)
    if row is None:
        raise PodcastNotFound(show_id)

    if row["rejected_lang"] and not force:
        return {"updated": False, "rejected": True, "error": "не русскоязычный подкаст"}
    if not _feed_is_stale(row, force):
        return {"updated": False, "rejected": bool(row["rejected_lang"]), "error": row["last_error"]}

    feed_url = row["feed_url"]
    if not feed_url:
        return {"updated": False, "rejected": False, "error": "у подкаста нет ссылки на ленту"}

    try:
        fetched = await _fetch_feed(feed_url, row["feed_etag"], row["feed_modified"])
    except PodcastError as exc:
        with connect(db_path) as conn:
            conn.execute(
                "UPDATE podcast_shows SET last_error = ? WHERE id = ?",
                (str(exc), show_id),
            )
        return {"updated": False, "rejected": False, "error": str(exc)}

    if fetched.status == 304:
        with connect(db_path) as conn:
            conn.execute(
                "UPDATE podcast_shows SET feed_fetched_at = datetime('now'), "
                "last_error = NULL WHERE id = ?",
                (show_id,),
            )
        return {"updated": False, "rejected": False, "error": None}

    try:
        feed = parse_feed(fetched.body or b"", show_id=show_id)
    except PodcastRssError as exc:
        with connect(db_path) as conn:
            conn.execute(
                "UPDATE podcast_shows SET last_error = ? WHERE id = ?",
                (str(exc), show_id),
            )
        return {"updated": False, "rejected": False, "error": str(exc)}

    russian = is_russian_feed(feed.language, feed.title, feed.description)
    with connect(db_path) as conn:
        if not russian:
            conn.execute(
                """
                UPDATE podcast_shows SET
                    title = CASE WHEN ? = 'Без названия' THEN title ELSE ? END,
                    author = COALESCE(?, author),
                    description = COALESCE(?, description),
                    cover_url = COALESCE(?, cover_url),
                    language = ?,
                    feed_etag = ?,
                    feed_modified = ?,
                    feed_fetched_at = datetime('now'),
                    last_error = NULL,
                    rejected_lang = 1
                WHERE id = ?
                """,
                (
                    feed.title,
                    feed.title,
                    feed.author,
                    feed.description,
                    feed.cover_url,
                    feed.language,
                    fetched.etag or row["feed_etag"],
                    fetched.last_modified or row["feed_modified"],
                    show_id,
                ),
            )
            return {"updated": True, "rejected": True, "error": "не русскоязычный подкаст"}

        conn.execute(
            """
            UPDATE podcast_shows SET
                title = CASE WHEN ? = 'Без названия' THEN title ELSE ? END,
                author = COALESCE(?, author),
                description = COALESCE(?, description),
                cover_url = COALESCE(?, cover_url),
                language = ?,
                feed_etag = ?,
                feed_modified = ?,
                feed_fetched_at = datetime('now'),
                last_error = NULL,
                rejected_lang = 0
            WHERE id = ?
            """,
            (
                feed.title,
                feed.title,
                feed.author,
                feed.description,
                feed.cover_url,
                feed.language,
                fetched.etag or row["feed_etag"],
                fetched.last_modified or row["feed_modified"],
                show_id,
            ),
        )
        count = _upsert_episodes(conn, show_id, feed)
    return {"updated": True, "rejected": False, "error": None, "episodes": count}


def state_from_progress(position_ms: int, duration_ms: int | None) -> tuple[bool, bool]:
    """Вернуть `(played, in_progress)` по позиции и длительности в миллисекундах."""
    pos = max(0, int(position_ms or 0))
    dur = int(duration_ms or 0)
    played = dur > 0 and pos * 100 >= dur * 95
    in_progress = pos > 0 and not played
    return played, in_progress


def _episode_card(row: sqlite3.Row) -> dict:
    position_ms = int(row["position_ms"] or 0)
    progress_duration = row["progress_duration_ms"]
    feed_duration_ms = int(row["duration"] or 0) * 1000
    if progress_duration is not None and int(progress_duration) > 0:
        duration_ms = int(progress_duration)
    else:
        duration_ms = feed_duration_ms
    played, in_progress = state_from_progress(position_ms, duration_ms)
    keys = row.keys()
    cover_url = row["cover_url"]
    if not cover_url and "show_cover_url" in keys:
        cover_url = row["show_cover_url"]
    card = {
        "id": row["id"],
        "show_id": row["show_id"],
        "title": row["title"],
        "description": row["description"],
        "published_at": row["published_at"],
        "duration": round(duration_ms / 1000) if duration_ms > 0 else None,
        "duration_ms": duration_ms,
        "episode_number": (
            row["episode_number"] if "episode_number" in keys else None
        ),
        "position_ms": position_ms,
        "played": played,
        "in_progress": in_progress,
        "cover_url": cover_url,
    }
    if "show_title" in keys:
        card["show_title"] = row["show_title"]
        card["show_author"] = row["show_author"]
    return card


async def show_detail(
    db_path: Path,
    user_id: str,
    show_id: str,
    *,
    force: bool = False,
    limit: int | None = None,
    offset: int = 0,
) -> dict:
    """Карточка шоу: обновляет ленту (если пора), отдаёт выпуски и прогресс.

    `limit`/`offset` включают серверную пагинацию списка выпусков (свежие
    сверху); без `limit` отдаются все выпуски, как раньше — старые клиенты
    не ломаются.
    """
    with connect(db_path) as conn:
        row = _show_row(conn, show_id)
    if row is None:
        raise PodcastNotFound(show_id)

    refresh_error: str | None = None
    if not row["rejected_lang"]:
        if not row["feed_url"] and row["apple_id"]:
            try:
                await lookup_feed(db_path, row["apple_id"])
            except PodcastError as exc:
                refresh_error = str(exc)
        if refresh_error is None:
            result = await refresh_show(db_path, show_id, force=force)
            refresh_error = result.get("error")

    with connect(db_path) as conn:
        row = _show_row(conn, show_id)
        if row is None:
            raise PodcastNotFound(show_id)
        if row["rejected_lang"]:
            raise PodcastError("не русскоязычный подкаст")
        if not row["feed_fetched_at"] and refresh_error:
            raise PodcastError(refresh_error)

        favorite = conn.execute(
            "SELECT 1 FROM podcast_favorites WHERE user_id = ? AND show_id = ?",
            (user_id, show_id),
        ).fetchone() is not None
        episodes_total = conn.execute(
            "SELECT COUNT(*) FROM podcast_episodes WHERE show_id = ?", (show_id,)
        ).fetchone()[0]
        safe_offset = max(0, int(offset))
        page_sql = """
            SELECT e.*, p.position_ms, p.duration_ms AS progress_duration_ms
              FROM podcast_episodes e
              LEFT JOIN podcast_progress p
                ON p.episode_id = e.id AND p.user_id = ?
             WHERE e.show_id = ?
             ORDER BY COALESCE(e.published_at, '') DESC, e.created_at DESC, e.id DESC
        """
        if limit is None:
            episode_rows = conn.execute(
                page_sql, (user_id, show_id)
            ).fetchall()
        else:
            safe_limit = max(1, min(int(limit), MAX_EPISODES_PER_PAGE))
            episode_rows = conn.execute(
                page_sql + " LIMIT ? OFFSET ?",
                (user_id, show_id, safe_limit, safe_offset),
            ).fetchall()

    episodes = [_episode_card(item) for item in episode_rows]
    show = _show_card(row, is_favorite=favorite)
    show["language"] = row["language"]
    show["last_error"] = row["last_error"]
    show["rejected_lang"] = bool(row["rejected_lang"])
    return {
        "status": "ok",
        "show": show,
        "episodes": episodes,
        "episodes_total": int(episodes_total),
        "has_more": safe_offset + len(episodes) < int(episodes_total),
        "refresh_error": refresh_error,
    }


# --- избранное (лайк шоу = подписка) и фоновое обновление ---------------------


def set_favorite(
    conn: sqlite3.Connection, user_id: str, show_id: str, favorite: bool
) -> bool:
    """Поставить/снять лайк шоу. Лайк шоу — он же подписка на обновления."""
    row = conn.execute(
        "SELECT rejected_lang FROM podcast_shows WHERE id = ?", (show_id,)
    ).fetchone()
    if row is None:
        raise PodcastNotFound(show_id)
    if favorite:
        if row["rejected_lang"]:
            raise PodcastError("не русскоязычный подкаст")
        conn.execute(
            "INSERT INTO podcast_favorites(user_id, show_id) VALUES(?, ?) "
            "ON CONFLICT(user_id, show_id) DO NOTHING",
            (user_id, show_id),
        )
    else:
        conn.execute(
            "DELETE FROM podcast_favorites WHERE user_id = ? AND show_id = ?",
            (user_id, show_id),
        )
    return bool(favorite)


def favorites_page(db_path: Path, user_id: str) -> dict:
    """«Избранное»: новые непрослушанные выпуски избранных шоу + сами шоу."""
    with connect(db_path) as conn:
        episode_rows = conn.execute(
            """
            SELECT e.*, p.position_ms, p.duration_ms AS progress_duration_ms,
                   s.title AS show_title, s.author AS show_author,
                   s.cover_url AS show_cover_url
              FROM podcast_favorites f
              JOIN podcast_episodes e ON e.show_id = f.show_id
              JOIN podcast_shows s ON s.id = e.show_id
              LEFT JOIN podcast_progress p
                ON p.episode_id = e.id AND p.user_id = f.user_id
             WHERE f.user_id = ?
               AND (
                    COALESCE(NULLIF(p.duration_ms, 0), COALESCE(e.duration, 0) * 1000) <= 0
                    OR COALESCE(p.position_ms, 0) * 100
                       < COALESCE(NULLIF(p.duration_ms, 0), COALESCE(e.duration, 0) * 1000) * 95
               )
             ORDER BY COALESCE(e.published_at, '') DESC, e.created_at DESC, e.id DESC
             LIMIT 30
            """,
            (user_id,),
        ).fetchall()
        show_rows = conn.execute(
            """
            SELECT s.*
              FROM podcast_favorites f
              JOIN podcast_shows s ON s.id = f.show_id
             WHERE f.user_id = ?
             ORDER BY f.created_at DESC, s.title COLLATE NOCASE
            """,
            (user_id,),
        ).fetchall()
    return {
        "status": "ok",
        "new_episodes": [_episode_card(row) for row in episode_rows],
        "shows": [_show_card(row, is_favorite=True) for row in show_rows],
    }


def _as_int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise PodcastError(f"{name}: ожидается число")
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError) as exc:
        raise PodcastError(f"{name}: ожидается число") from exc


def record_progress(
    conn: sqlite3.Connection,
    user_id: str,
    episode_id: str,
    position_ms: Any,
    duration_ms: Any = None,
) -> dict:
    """Сохранить позицию выпуска; `played` считается по порогу 95%."""
    episode = conn.execute(
        "SELECT duration FROM podcast_episodes WHERE id = ?", (episode_id,)
    ).fetchone()
    if episode is None:
        raise PodcastNotFound(episode_id)

    pos = _as_int(position_ms, "position_ms")
    raw_duration = None if duration_ms is None else _as_int(duration_ms, "duration_ms")
    player_duration = raw_duration if raw_duration and raw_duration > 0 else None
    feed_duration_ms = int(episode["duration"] or 0) * 1000
    existing = conn.execute(
        "SELECT duration_ms FROM podcast_progress WHERE user_id = ? AND episode_id = ?",
        (user_id, episode_id),
    ).fetchone()
    stored_duration = existing["duration_ms"] if existing else None
    effective_duration = (
        player_duration
        or (int(stored_duration) if stored_duration else 0)
        or feed_duration_ms
    )
    if effective_duration > 0:
        pos = max(0, min(pos, effective_duration))
    else:
        pos = max(0, pos)

    conn.execute(
        """
        INSERT INTO podcast_progress(user_id, episode_id, position_ms, duration_ms, updated_at)
        VALUES(?, ?, ?, ?, datetime('now'))
        ON CONFLICT(user_id, episode_id) DO UPDATE SET
            position_ms = excluded.position_ms,
            duration_ms = COALESCE(excluded.duration_ms, podcast_progress.duration_ms),
            updated_at = datetime('now')
        """,
        (user_id, episode_id, pos, player_duration),
    )
    played, in_progress = state_from_progress(pos, effective_duration)
    return {
        "status": "ok",
        "episode_id": episode_id,
        "position_ms": pos,
        "duration_ms": effective_duration,
        "played": played,
        "in_progress": in_progress,
    }


def dismiss_progress(conn: sqlite3.Connection, user_id: str, episode_id: str) -> bool:
    """Убрать выпуск из «Дослушать»: удалить личную строку прогресса.

    Возвращает True, если строка была и удалена; повторный вызов безопасен.
    """
    episode = conn.execute(
        "SELECT 1 FROM podcast_episodes WHERE id = ?", (episode_id,)
    ).fetchone()
    if episode is None:
        raise PodcastNotFound(episode_id)
    cursor = conn.execute(
        "DELETE FROM podcast_progress WHERE user_id = ? AND episode_id = ?",
        (user_id, episode_id),
    )
    return cursor.rowcount > 0


def continue_page(db_path: Path, user_id: str) -> dict:
    """«Дослушать»: любые начатые выпуски (1–94%), свежие по прослушиванию."""
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT e.*, p.position_ms, p.duration_ms AS progress_duration_ms,
                   s.title AS show_title, s.author AS show_author,
                   s.cover_url AS show_cover_url
              FROM podcast_progress p
              JOIN podcast_episodes e ON e.id = p.episode_id
              JOIN podcast_shows s ON s.id = e.show_id
             WHERE p.user_id = ?
               AND p.position_ms > 0
               AND (
                    COALESCE(NULLIF(p.duration_ms, 0), COALESCE(e.duration, 0) * 1000) <= 0
                    OR p.position_ms * 100
                       < COALESCE(NULLIF(p.duration_ms, 0), COALESCE(e.duration, 0) * 1000) * 95
               )
             ORDER BY p.updated_at DESC, p.rowid DESC
             LIMIT 100
            """,
            (user_id,),
        ).fetchall()
    return {"status": "ok", "episodes": [_episode_card(row) for row in rows]}


# --- звук подкаста: 302 на enclosure или прокси-поток с Range -----------------


async def episode_audio_url(db_path: Path, episode_id: str) -> str:
    """Проверенный сохранённый URL аудио выпуска (для 302 и прокси)."""
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT audio_url FROM podcast_episodes WHERE id = ?", (episode_id,)
        ).fetchone()
    if row is None:
        raise PodcastNotFound(episode_id)
    url = str(row["audio_url"] or "").strip()
    if not url:
        raise PodcastError("у выпуска нет аудио")
    return await validate_public_https_url(url)


async def open_episode_audio(
    db_path: Path, episode_id: str, range_header: str | None = None
) -> httpx.Response:
    """Открыть поток аудио выпуска: https, ручные редиректы, Range, без диска."""
    current = await episode_audio_url(db_path, episode_id)
    headers = {"User-Agent": "DMU-Podcasts/1.0"}
    if range_header:
        headers["range"] = range_header
    for _ in range(MAX_FEED_REDIRECTS + 1):
        await validate_public_https_url(current)
        request = _stream_client().build_request("GET", current, headers=headers)
        try:
            response = await _stream_client().send(request, stream=True)
        except httpx.HTTPError as exc:
            raise PodcastError(f"источник недоступен: {type(exc).__name__}") from exc
        if response.status_code in (301, 302, 303, 307, 308):
            location = response.headers.get("location")
            await response.aclose()
            if not location:
                raise PodcastError("источник ответил редиректом без адреса")
            current = urljoin(current, location)
            continue
        if response.status_code >= 400:
            status = response.status_code
            await response.aclose()
            raise PodcastError(f"источник ответил HTTP {status}")
        return response
    raise PodcastError("источник зациклил редиректы")


async def refresh_favorite_feeds(db_path: Path, *, concurrency: int = 2) -> dict:
    """Обновить ленты шоу, которые есть в избранном хотя бы у одного человека."""
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT DISTINCT show_id FROM podcast_favorites"
        ).fetchall()
    show_ids = [row["show_id"] for row in rows]
    if not show_ids:
        return {"checked": 0, "updated": 0, "errors": 0}

    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def one(show_id: str) -> dict:
        async with semaphore:
            try:
                return await refresh_show(db_path, show_id, force=False)
            except PodcastNotFound:
                return {"updated": False, "error": "not found"}
            except Exception as exc:  # noqa: BLE001 — фон не должен падать
                logger.warning("не удалось обновить подкаст %s: %s", show_id, type(exc).__name__)
                return {"updated": False, "error": type(exc).__name__}

    results = await asyncio.gather(*(one(show_id) for show_id in show_ids))
    return {
        "checked": len(results),
        "updated": sum(1 for item in results if item.get("updated")),
        "errors": sum(1 for item in results if item.get("error")),
    }


async def podcast_refresh_loop(db_path: Path, *, interval: float = 1800.0) -> None:
    """Фоновое обновление избранных лент; ошибки логируются, цикл живёт."""
    while True:
        try:
            await refresh_favorite_feeds(db_path)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("podcast_refresh_loop: %s", type(exc).__name__)
        await asyncio.sleep(interval)
