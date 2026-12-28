"""Каталог: метаданные треков, альбомов и исполнителей.

Источник для метаданных — Deezer (публичный API, без ключа). Звук берётся отдельно,
сервером, поэтому здесь только карточки и 30-секундные превью.

Правило: метаданные — из каталога, файл — из источников. Не смешиваем.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from .db import connect
from .tracks import ensure_album, ensure_artist

DEEZER_API = "https://api.deezer.com"
CACHE_TTL_SECONDS = 600
TIMEOUT_SECONDS = 10
# Сколько запросов к Deezer уходит одновременно. Лимит там считается по IP, а
# «Главная» 2026-12-20 подняла веером сотни клиентов на одного пользователя:
# 429-шторм, ~1 ГБ памяти и обмен в swap на 2 ГБ VPS. Очередь в памяти почти
# бесплатна, сокет и TLS-клиент на каждый запрос — нет.
MAX_CONCURRENT_REQUESTS = 8

# Клиент и семафор привязаны к event loop: тесты создают свой на каждый тест.
_clients: dict[object, httpx.AsyncClient] = {}
_semaphores: dict[object, asyncio.Semaphore] = {}


def _shared_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(timeout=TIMEOUT_SECONDS)
        _clients[loop] = client
    return client


def _semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    semaphore = _semaphores.get(loop)
    if semaphore is None:
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
        _semaphores[loop] = semaphore
    return semaphore


async def aclose() -> None:
    """Закрыть общий клиент этого event loop (остановка приложения)."""
    loop = asyncio.get_running_loop()
    client = _clients.pop(loop, None)
    _semaphores.pop(loop, None)
    if client is not None and not client.is_closed:
        await client.aclose()


class CatalogError(Exception):
    """Каталог недоступен или ответил ошибкой."""


def _cache_key(path: str, params: dict[str, Any]) -> str:
    return f"{path}?{urlencode(sorted((k, str(v)) for k, v in params.items()))}"


def cache_get(db_path: Path, key: str, ttl: int = CACHE_TTL_SECONDS) -> dict | None:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT payload FROM catalog_cache "
            "WHERE key = ? AND fetched_at > datetime('now', ?)",
            (key, f"-{ttl} seconds"),
        ).fetchone()
    return json.loads(row["payload"]) if row else None


def cache_put(db_path: Path, key: str, payload: dict) -> None:
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO catalog_cache(key, payload, fetched_at) "
            "VALUES(?, ?, datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET payload = excluded.payload, "
            "fetched_at = excluded.fetched_at",
            (key, json.dumps(payload, ensure_ascii=False)),
        )


async def deezer(path: str, params: dict[str, Any], db_path: Path, *, ttl: int = CACHE_TTL_SECONDS) -> dict:
    """Ответ Deezer с кэшем в `catalog_cache`.

    `ttl` нужен «волне»: про артиста данные меняются медленно, и час кэша
    экономит десяток запросов на каждый заход. Только чтение и кэш — аудио здесь
    не появляется и не появится.
    """
    key = _cache_key(path, params)
    cached = cache_get(db_path, key, ttl=ttl)
    if cached is not None:
        return cached

    # Холодная волна/главная делают десятки запросов разом: Deezer отвечает
    # 429/5xx/квотой (код 4) или рвёт соединение. Короткий повтор с backoff
    # спасает первый заход, не превращая долгий сбой в бесконечное ожидание.
    attempts = 3
    last_error = "unknown error"
    payload: dict | None = None
    for attempt in range(attempts):
        try:
            async with _semaphore():
                response = await _shared_client().get(
                    f"{DEEZER_API}{path}", params=params
                )
            if response.status_code == 429 or response.status_code >= 500:
                last_error = f"Deezer unavailable: HTTP {response.status_code}"
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.6 * (attempt + 1))
                    continue
                raise CatalogError(last_error)
            response.raise_for_status()
            payload = response.json()
        except httpx.HTTPError as exc:
            last_error = f"Deezer unavailable: {exc}"
            if attempt + 1 < attempts and isinstance(
                exc, (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError)
            ):
                await asyncio.sleep(0.6 * (attempt + 1))
                continue
            raise CatalogError(last_error) from exc

        if isinstance(payload, dict) and payload.get("error"):
            error = payload["error"]
            if error.get("code") == 4 and attempt + 1 < attempts:
                # Deezer Quota limit exceeded иногда приходит телом при HTTP 200.
                last_error = f"Deezer error 4: {error.get('message')}"
                await asyncio.sleep(0.6 * (attempt + 1))
                payload = None
                continue
            raise CatalogError(f"Deezer error {error.get('code')}: {error.get('message')}")
        break

    if payload is None:
        raise CatalogError(last_error)
    cache_put(db_path, key, payload)
    return payload


def _cover(album: dict | None) -> str | None:
    if not album:
        return None
    return album.get("cover_medium") or album.get("cover") or album.get("cover_small")


def release_year(raw: dict) -> int | None:
    """Год выпуска из ответа Deezer: `release_date` трека/альбома или готовый `year`.

    В выдаче `/search`, `/chart` и `/artist/top` даты нет — тогда `None`;
    `/track/{id}`, `/album/{id}` и `/artist/{id}/albums` её отдают.
    """
    album = raw.get("album")
    candidates = [
        raw.get("release_date"),
        album.get("release_date") if isinstance(album, dict) else None,
        raw.get("year"),
    ]
    for value in candidates:
        text = str(value or "").strip()
        if len(text) >= 4 and text[:4].isdigit():
            year = int(text[:4])
            if year > 0:
                return year
    return None


def track_item(raw: dict) -> dict:
    return {
        "id": str(raw.get("id")),
        "title": raw.get("title_short") or raw.get("title"),
        "version": raw.get("title_version") or "",
        "artist": (raw.get("artist") or {}).get("name"),
        "artist_id": str((raw.get("artist") or {}).get("id") or ""),
        "album": (raw.get("album") or {}).get("title"),
        "album_id": str((raw.get("album") or {}).get("id") or ""),
        "duration": raw.get("duration"),
        "explicit": bool(raw.get("explicit_lyrics")),
        "preview": raw.get("preview"),
        "cover": _cover(raw.get("album")),
        "year": release_year(raw),
        "source": "deezer",
    }


def album_item(raw: dict) -> dict:
    return {
        "id": str(raw.get("id")),
        "title": raw.get("title"),
        "artist": (raw.get("artist") or {}).get("name"),
        "artist_id": str((raw.get("artist") or {}).get("id") or ""),
        "tracks": raw.get("nb_tracks"),
        "year": (raw.get("release_date") or "")[:4] or None,
        "cover": _cover(raw),
        "source": "deezer",
    }


def artist_item(raw: dict) -> dict:
    return {
        "id": str(raw.get("id")),
        "name": raw.get("name"),
        "albums": raw.get("nb_album"),
        "fans": raw.get("nb_fan"),
        "picture": raw.get("picture_medium") or raw.get("picture"),
        "source": "deezer",
    }


# --- Кириллица → латиница для поиска в Deezer ------------------------------
# Deezer индексирует по латинскому написанию артиста: «Krapiva Jazz» находится
# по `krapiva jazz`, но не по `крапива джаз`. Поэтому кириллический запрос
# дополнительно транслитерируется, а результаты обоих поисков сливаются.
# Заимствования (жанры) пишем по-английски: «джаз» → `jazz`, а не `dzhaz`.
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}
_LOANWORDS = {
    "джаз": "jazz", "рок": "rock", "блюз": "blues", "поп": "pop", "рэп": "rap",
    "хип-хоп": "hip hop", "хип": "hip", "хоп": "hop", "метал": "metal",
    "металл": "metal", "панк": "punk", "фанк": "funk", "соул": "soul",
    "кантри": "country", "регги": "reggae", "техно": "techno", "хаус": "house",
    "транс": "trance", "дабстеп": "dubstep", "инди": "indie",
    "электроника": "electronic", "лоуфай": "lofi", "лоу-фай": "lofi",
}


def _has_cyrillic(text: str) -> bool:
    return any("\u0400" <= ch <= "\u04ff" for ch in text)


def latin_hint(query: str) -> str:
    """Латинская подсказка для кириллицы: «Сектор Газа» → `sektor gaza`."""
    words = []
    for word in query.split():
        low = word.casefold().replace("ё", "е")
        if low in _LOANWORDS:
            words.append(_LOANWORDS[low])
        else:
            words.append("".join(_TRANSLIT.get(ch, ch) for ch in low))
    return " ".join(words).strip()


_WORDS = re.compile(r"[0-9]+(?:st|nd|rd|th)?|[^\W\d_]+", re.UNICODE)


def _words(text: Any) -> list[str]:
    return _WORDS.findall(str(text or "").casefold())


def _album_track_items(detail: dict) -> list[dict]:
    """Треки альбома в формате `/api/search`, с номерами по порядку Deezer."""
    album_id = str(detail.get("id") or "")
    album_title = detail.get("title")
    cover = _cover(detail)
    items: list[dict] = []
    raw_tracks = (detail.get("tracks") or {}).get("data") or []
    for index, raw in enumerate(raw_tracks, start=1):
        item = track_item(raw)
        item["album"] = album_title
        item["album_id"] = album_id
        item["cover"] = item["cover"] or cover
        # В `/album` отдельного поля позиции нет — порядок массива и есть порядок.
        item["track_no"] = raw.get("track_position") or index
        item["disc_no"] = raw.get("disk_number") or 1
        items.append(item)
    return items


def _dedup_by_id(items: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for item in items:
        key = str(item.get("id") or "")
        if key and key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _merge(groups: list[list[dict]]) -> list[dict]:
    """Чередуем группы по одному, дубли по id выкидываем."""
    seen: set = set()
    out: list[dict] = []
    idx = [0] * len(groups)
    while True:
        progressed = False
        for gi, group in enumerate(groups):
            if idx[gi] < len(group):
                item = group[idx[gi]]
                idx[gi] += 1
                progressed = True
                key = item.get("id")
                if key not in seen:
                    seen.add(key)
                    out.append(item)
        if not progressed:
            break
    return out


def _norm_tokens(text: Any) -> set[str]:
    return {word.replace("ё", "е") for word in _WORDS.findall(str(text or "").casefold())}


def _query_groups(query: str) -> list[set[str]]:
    """Словесные группы запроса: слово + его транслит/заимствование.

    «крапива джаз» → `[{крапива, krapiva}, {джаз, jazz}]`. Совпадение с любой
    формой слова засчитывается как одна группа — кириллица и латиница
    равноправны, а не «сначала оригинал, потом что-нибудь».
    """
    groups: list[set[str]] = []
    for word in query.split():
        variants = _norm_tokens(word)
        if not variants:
            continue
        variants |= _norm_tokens(latin_hint(word))
        groups.append(variants)
    return groups


def _match_score(groups: list[set[str]], *texts: Any) -> int:
    if not groups:
        return 0
    tokens: set[str] = set()
    for text in texts:
        tokens |= _norm_tokens(text)
    return sum(1 for group in groups if group & tokens)


def _ranked(items: list[dict], groups: list[set[str]], text_of) -> list[dict]:
    """Стабильная сортировка по числу совпавших групп запроса."""
    scored = [
        (index, _match_score(groups, text_of(item)), item)
        for index, item in enumerate(items)
    ]
    scored.sort(key=lambda entry: (-entry[1], entry[0]))
    return [item for _, _, item in scored]


def artist_name_key(text: Any) -> str:
    """Ключ имени артиста через транслит: «Сектор Газа» == «Sektor Gaza»."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    tokens = _words(latin_hint(raw))
    return " ".join(tokens) if tokens else raw.casefold()


def _artist_popularity(raw: dict) -> tuple[int, int, int]:
    def as_int(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    albums = as_int(raw.get("nb_album"))
    return (1 if albums > 0 else 0, albums, as_int(raw.get("nb_fan")))


def _rank_artists(items: list[dict], groups: list[set[str]]) -> list[dict]:
    """Совпадение слов → артист с альбомами/популярнее → порядок Deezer.

    Дубли одного имени в кириллице и латинице схлопываются в одну карточку:
    иначе пустая заглушка Deezer («Сектор Газа», 0 альбомов) стоит рядом с
    настоящим артистом («Sektor Gaza», 16 альбомов).
    """
    scored = []
    for index, item in enumerate(items):
        score = _match_score(groups, item.get("name"))
        pop = _artist_popularity(item)
        scored.append((index, score, pop, item))
    scored.sort(key=lambda row: (-row[1], tuple(-v for v in row[2]), row[0]))
    ranked: list[dict] = []
    seen_names: set[str] = set()
    for _, _, _, item in scored:
        key = artist_name_key(item.get("name"))
        if key and key in seen_names:
            continue
        if key:
            seen_names.add(key)
        ranked.append(item)
    return ranked


async def search(db_path: Path, query: str, limit: int = 25) -> dict:
    """Поиск треков и артистов в Deezer. Альбомы по названию не ищем.

    Для кириллицы запрашиваем и оригинал, и латинскую подсказку — все запросы
    параллельно. Выдачу сортируем по совпадению слов запроса (или транслита) с
    артистом/названием: иначе Deezer по «крапива джаз» отдаёт караоке-мусор, а
    Latin-named «Krapiva Jazz» теряется за ним. Исполнителей, чьё имя совпало с
    запросом, добавляем в артистов из найденных треков: `/search/artist` по
    «krapiva» сам «Krapiva Jazz» не отдаёт.
    """
    queries = [query]
    if _has_cyrillic(query):
        hint = latin_hint(query)
        if hint and hint.lower() != query.strip().lower():
            queries.append(hint)

    # Оригинал и подсказка, треки и артисты — всё разом. Альбомный срез
    # (`/search/album`) не нужен: поиск по названию альбома убран.
    per_query_limit = limit // 2 or 1
    tasks: list = []
    for q in queries:
        tasks.append(deezer("/search", {"q": q, "limit": limit}, db_path))
        tasks.append(deezer("/search/artist", {"q": q, "limit": per_query_limit}, db_path))
    results = await asyncio.gather(*tasks, return_exceptions=True)

    if all(isinstance(result, BaseException) for result in results):
        first = next(result for result in results if isinstance(result, BaseException))
        raise CatalogError(str(first))

    per_q_tracks: list[list[dict]] = []
    per_q_artists: list[list[dict]] = []
    for index in range(len(queries)):
        track_result = results[index * 2]
        artist_result = results[index * 2 + 1]
        tracks = [] if isinstance(track_result, BaseException) else (track_result.get("data", []) or [])
        artists = [] if isinstance(artist_result, BaseException) else (artist_result.get("data", []) or [])
        per_q_tracks.append(tracks)
        per_q_artists.append(artists)

    groups = _query_groups(query)

    raw_tracks = _ranked(
        _merge(per_q_tracks),
        groups,
        lambda raw: " ".join(
            [str((raw.get("artist") or {}).get("name") or ""), str(raw.get("title_short") or raw.get("title") or "")]
        ),
    )

    raw_artists = _merge(per_q_artists)
    known_artist_ids = {str(raw.get("id") or "") for raw in raw_artists if raw.get("id") is not None}
    derived: list[dict] = []
    for raw in raw_tracks:
        artist = raw.get("artist") or {}
        artist_id = str(artist.get("id") or "")
        artist_name = str(artist.get("name") or "")
        if not artist_id or artist_id in known_artist_ids:
            continue
        if _match_score(groups, artist_name) <= 0:
            continue
        known_artist_ids.add(artist_id)
        derived.append({"id": artist.get("id"), "name": artist_name})

    artists_ranked = _rank_artists(raw_artists + derived, groups)

    return {
        "query": query,
        "tracks": [track_item(item) for item in raw_tracks[:limit]],
        # Поиск по названию альбома убран; альбомы остаются в /album и /artist.
        "albums": [],
        "artists": [artist_item(item) for item in artists_ranked[:limit]],
    }


async def artist_with_albums(db_path: Path, artist_id: str) -> dict:
    artist = await deezer(f"/artist/{artist_id}", {}, db_path)
    albums = await deezer(f"/artist/{artist_id}/albums", {"limit": 50}, db_path)
    return {
        "artist": artist_item(artist),
        "albums": [album_item(item) for item in albums.get("data", [])],
    }


ARTIST_PAGE_TTL = 3600


async def _fetch_artist_bundle(
    db_path: Path, raw: str
) -> tuple[dict | None, dict | None, dict | None, dict | None, str | None]:
    results = await asyncio.gather(
        deezer(f"/artist/{raw}", {}, db_path, ttl=ARTIST_PAGE_TTL),
        deezer(f"/artist/{raw}/albums", {"limit": 100}, db_path, ttl=ARTIST_PAGE_TTL),
        deezer(f"/artist/{raw}/top", {"limit": 20}, db_path, ttl=ARTIST_PAGE_TTL),
        deezer(f"/artist/{raw}/related", {"limit": 8}, db_path, ttl=ARTIST_PAGE_TTL),
        return_exceptions=True,
    )
    payloads = [None if isinstance(result, Exception) else result for result in results]
    error = next((str(result) for result in results if isinstance(result, Exception)), None)
    return payloads[0], payloads[1], payloads[2], payloads[3], error


async def _resolve_artist_alias(
    db_path: Path, raw: str, artist_raw: dict
) -> str | None:
    """Пустой дубль Deezer в кириллице → тот же артист в латинице с альбомами.

    У Deezer бывают пары «Сектор Газа» (0 альбомов) и «Sektor Gaza» (16):
    сравниваем имена после транслита и выбираем кандидата с дискографией.
    """
    name = str(artist_raw.get("name") or "").strip()
    key = artist_name_key(name)
    if not key:
        return None
    queries = [name]
    hint = latin_hint(name)
    if hint and hint != name.casefold():
        queries.append(hint)
    candidates: list[dict] = []
    for query in queries:
        try:
            found = await deezer(
                "/search/artist", {"q": query, "limit": 12}, db_path, ttl=ARTIST_PAGE_TTL
            )
        except CatalogError:
            continue
        if isinstance(found, dict):
            candidates.extend(
                item for item in found.get("data") or [] if isinstance(item, dict)
            )
    best: tuple[tuple[int, int], str] | None = None
    for item in candidates:
        candidate_id = str(item.get("id") or "")
        if not candidate_id or candidate_id == raw:
            continue
        if artist_name_key(item.get("name")) != key:
            continue
        try:
            albums_count = int(item.get("nb_album") or 0)
            fans_count = int(item.get("nb_fan") or 0)
        except (TypeError, ValueError):
            continue
        if albums_count <= 0:
            continue
        rank = (albums_count, fans_count)
        if best is None or rank > best[0]:
            best = (rank, candidate_id)
    return best[1] if best else None


async def artist_page(db_path: Path, artist_id: str) -> dict:
    """Экран артиста: вся дискография Deezer, топ, похожие + ensure в каталоге.

    Каждый источник деградирует отдельно: упавший топ или похожие не должны
    прятать дискографию. Если Deezer недоступен целиком, отдаём локальные
    альбомы артиста (как старый `getArtist`), а без локального артиста — ошибка.
    """
    raw = str(artist_id or "").strip()
    if raw.startswith("ar_"):
        raw = raw[3:]
    local_id = f"ar_{raw}" if raw else str(artist_id or "")
    if not raw.isdigit():
        raise CatalogError(f"Artist not found: {artist_id}")

    artist_raw, albums_raw, top_raw, related_raw, fetch_error = await _fetch_artist_bundle(
        db_path, raw
    )

    # Пустая кириллическая заглушка Deezer: ищем настоящего артиста по имени.
    if (
        isinstance(artist_raw, dict)
        and isinstance(albums_raw, dict)
        and not (albums_raw.get("data") or [])
    ):
        alias_id = await _resolve_artist_alias(db_path, raw, artist_raw)
        if alias_id:
            alias_artist, alias_albums, alias_top, alias_related, _ = await _fetch_artist_bundle(
                db_path, alias_id
            )
            if (
                isinstance(alias_artist, dict)
                and isinstance(alias_albums, dict)
                and (alias_albums.get("data") or [])
            ):
                raw = alias_id
                local_id = f"ar_{raw}"
                artist_raw = alias_artist
                albums_raw = alias_albums
                top_raw = alias_top if isinstance(alias_top, dict) else top_raw
                related_raw = alias_related if isinstance(alias_related, dict) else related_raw

    artist_card: dict
    artist_name = ""
    if isinstance(artist_raw, dict):
        item = artist_item(artist_raw)
        artist_name = str(item.get("name") or "")
        artist_card = {
            "id": local_id,
            "name": artist_name,
            "coverArt": None,
            "artistImageUrl": item.get("picture"),
            "albumCount": 0,
            "starred": None,
        }
    else:
        with connect(db_path) as conn:
            row = conn.execute(
                "SELECT id, name, cover_art FROM artists WHERE id = ?",
                (local_id,),
            ).fetchone()
        if row is None:
            raise CatalogError(fetch_error or f"Artist not found: {artist_id}")
        artist_name = str(row["name"] or "")
        artist_card = {
            "id": row["id"],
            "name": artist_name,
            "coverArt": row["cover_art"],
            "artistImageUrl": None,
            "albumCount": 0,
            "starred": None,
        }

    albums: list[dict] = []
    if isinstance(albums_raw, dict):
        raw_items = [
            entry
            for entry in albums_raw.get("data") or []
            if isinstance(entry, dict) and entry.get("id")
        ]
        raw_items.sort(key=lambda entry: str(entry.get("release_date") or ""), reverse=True)
        with connect(db_path) as conn:
            ensured_artist = ensure_artist(conn, raw, artist_name)
            for entry in raw_items:
                mapped = album_item(entry)
                album_local_id = ensure_album(
                    conn,
                    mapped["id"],
                    ensured_artist,
                    mapped.get("title") or "",
                    mapped.get("cover"),
                )
                conn.execute(
                    "UPDATE albums SET year = COALESCE(year, ?), cover_art = COALESCE(cover_art, ?) "
                    "WHERE id = ?",
                    (mapped.get("year"), mapped.get("cover"), album_local_id),
                )
                albums.append(
                    {
                        "id": album_local_id,
                        "name": mapped.get("title"),
                        "artist": artist_name,
                        "artistId": ensured_artist,
                        "coverArt": album_local_id,
                        # URL обложки для веба: `coverArt` — локальный id, а не картинка.
                        "cover": mapped.get("cover"),
                        "songCount": int(mapped.get("tracks") or 0),
                        "duration": 0,
                        "year": mapped.get("year"),
                        "genre": None,
                        "starred": None,
                    }
                )
    else:
        # Deezer лёг: локальные альбомы (прежний getArtist).
        with connect(db_path) as conn:
            rows = conn.execute(
                """
                SELECT al.id, al.name, al.year, al.artist_id, al.cover_art AS cover,
                       COUNT(t.id) AS song_count,
                       COALESCE(SUM(t.duration), 0) AS total_duration
                  FROM albums al
                  LEFT JOIN tracks t ON t.album_id = al.id
                 WHERE al.artist_id = ?
                 GROUP BY al.id
                 ORDER BY al.year, al.name COLLATE NOCASE
                """,
                (local_id,),
            ).fetchall()
        albums = [
            {
                "id": row["id"],
                "name": row["name"],
                "artist": artist_name,
                "artistId": row["artist_id"],
                "coverArt": row["id"],
                "cover": row["cover"],
                "songCount": int(row["song_count"] or 0),
                "duration": int(row["total_duration"] or 0),
                "year": row["year"],
                "genre": None,
                "starred": None,
            }
            for row in rows
        ]
    artist_card["albumCount"] = len(albums)

    top_cards: list[dict] = []
    if isinstance(top_raw, dict):
        from . import wave  # локальный импорт: wave уже зависит от catalog

        raw_tracks = [
            entry for entry in top_raw.get("data") or [] if isinstance(entry, dict)
        ]
        cards = wave._tracks(raw_tracks, "top")
        mapping = wave.persist_tracks(db_path, cards)
        seen_ids: set[str] = set()
        for card in cards:
            canonical_id = mapping.get(str(card.get("id")), f"tr_{card.get('id')}")
            if canonical_id in seen_ids:
                continue
            seen_ids.add(canonical_id)
            top_cards.append(wave.to_song(card, canonical_id=canonical_id))

    similar: list[dict] = []
    if isinstance(related_raw, dict):
        for entry in related_raw.get("data") or []:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            similar.append(
                {
                    "id": f"ar_{entry.get('id')}",
                    "name": entry.get("name") or "",
                    "coverArt": None,
                    "artistImageUrl": entry.get("picture_medium") or entry.get("picture"),
                    "albumCount": 0,
                    "starred": None,
                }
            )
    return {
        "status": "ok",
        "artist": artist_card,
        "albums": albums,
        "top": top_cards,
        "similar": similar,
    }


async def track_preview(db_path: Path, deezer_id: str, *, ttl: int = 300) -> str | None:
    """Свежий preview URL по Deezer id.

    Токен `hdnea` живёт около 15 минут, поэтому кэш короткий. Кэшировать ответ
    волны на час нельзя: к моменту клика ссылка уже мертва (403 от CDN).
    """
    payload = await deezer(f"/track/{deezer_id}", {}, db_path, ttl=ttl)
    preview = payload.get("preview")
    return preview if isinstance(preview, str) and preview else None


async def album_with_tracks(db_path: Path, album_id: str) -> dict:
    album = await deezer(f"/album/{album_id}", {}, db_path)
    album_card = album_item(album)
    # В ответе /album/{id} у треков может не быть вложенного album — подставляем
    # из карточки, а позицию берём из порядка Deezer.
    return {"album": album_card, "tracks": _album_track_items(album)}
