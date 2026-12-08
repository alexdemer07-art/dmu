"""Каталог: метаданные треков, альбомов и исполнителей.

Источник для метаданных — Deezer (публичный API, без ключа). Звук берётся отдельно,
воркером на ПК, поэтому здесь только карточки и 30-секундные превью.

Правило: метаданные — из каталога, файл — из источников. Не смешиваем.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from .db import connect

DEEZER_API = "https://api.deezer.com"
CACHE_TTL_SECONDS = 600
TIMEOUT_SECONDS = 10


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

    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            response = await client.get(f"{DEEZER_API}{path}", params=params)
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPError as exc:
        raise CatalogError(f"Deezer unavailable: {exc}") from exc

    if isinstance(payload, dict) and payload.get("error"):
        error = payload["error"]
        raise CatalogError(f"Deezer error {error.get('code')}: {error.get('message')}")

    cache_put(db_path, key, payload)
    return payload


def _cover(album: dict | None) -> str | None:
    if not album:
        return None
    return album.get("cover_medium") or album.get("cover") or album.get("cover_small")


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
    """Латинская подсказка для кириллицы: «крапива джаз» → `krapiva jazz`."""
    words = []
    for word in query.split():
        low = word.lower()
        if low in _LOANWORDS:
            words.append(_LOANWORDS[low])
        else:
            words.append("".join(_TRANSLIT.get(ch, ch) for ch in word))
    return " ".join(words).strip()


async def search(db_path: Path, query: str, limit: int = 25) -> dict:
    """Три среза каталога. Для кириллицы — плюс латинская транслитерация.

    Оригинал и подсказку ищем оба и **чередуем** по одному (после дедупа по id):
    кириллический артист найдётся кириллицей, а Latin-named вроде «Krapiva Jazz»
    — транслитерацией. Чередование важно: `search3` берёт первые `limit`, и при
    простом «оригинал + транслит» латинские результаты срезались бы целиком.
    """
    queries = [query]
    if _has_cyrillic(query):
        hint = latin_hint(query)
        if hint and hint.lower() != query.strip().lower():
            queries.append(hint)

    per_q_tracks: list[list[dict]] = []
    per_q_albums: list[list[dict]] = []
    per_q_artists: list[list[dict]] = []
    for q in queries:
        per_q_tracks.append((await deezer("/search", {"q": q, "limit": limit}, db_path)).get("data", []) or [])
        per_q_albums.append((await deezer("/search/album", {"q": q, "limit": limit // 2 or 1}, db_path)).get("data", []) or [])
        per_q_artists.append((await deezer("/search/artist", {"q": q, "limit": limit // 2 or 1}, db_path)).get("data", []) or [])

    def _merge(groups: list[list[dict]]) -> list[dict]:
        seen: set = set()
        out: list[dict] = []
        idx = [0] * len(groups)
        while True:
            progressed = False
            for gi, g in enumerate(groups):
                if idx[gi] < len(g):
                    item = g[idx[gi]]
                    idx[gi] += 1
                    progressed = True
                    key = item.get("id")
                    if key not in seen:
                        seen.add(key)
                        out.append(item)
            if not progressed:
                break
        return out

    return {
        "query": query,
        "tracks": [track_item(item) for item in _merge(per_q_tracks)],
        "albums": [album_item(item) for item in _merge(per_q_albums)],
        "artists": [artist_item(item) for item in _merge(per_q_artists)],
    }


async def artist_with_albums(db_path: Path, artist_id: str) -> dict:
    artist = await deezer(f"/artist/{artist_id}", {}, db_path)
    albums = await deezer(f"/artist/{artist_id}/albums", {"limit": 50}, db_path)
    return {
        "artist": artist_item(artist),
        "albums": [album_item(item) for item in albums.get("data", [])],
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
    tracks = []
    for raw in (album.get("tracks") or {}).get("data", []):
        # В ответе /album/{id} у треков нет вложенного album — подставляем из карточки.
        item = track_item(raw)
        item["album"] = album_card["title"]
        item["album_id"] = album_card["id"]
        item["cover"] = item["cover"] or album_card["cover"]
        tracks.append(item)
    return {"album": album_card, "tracks": tracks}
