"""Каталог: метаданные треков, альбомов и исполнителей.

Источник для метаданных — Deezer (публичный API, без ключа). Звук берётся отдельно,
воркером на ПК, поэтому здесь только карточки и 30-секундные превью.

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
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                response = await client.get(f"{DEEZER_API}{path}", params=params)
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


# --- Альбомный запрос ------------------------------------------------------
# «from zero» — это ещё и имя группы From Zero. Deezer в таком случае отдаёт
# её треки, а от Linkin Park оставляет два вступления, и человек, искавший
# альбом, видит мусор. Поэтому если запрос похож на название альбома, треки
# этого альбома идут первыми, а рядом встают его версии (Deluxe, A Cappellas).
# Сравнение — по «ядру» названия: скобки и хвосты вроде «Deluxe Edition»,
# «20th Anniversary Edition» или «A Cappellas + Instrumentals» отрезаются.
_PARENS = re.compile(r"[\(\{\[][^\)\}\]]*[\)\}\]]")
_WORDS = re.compile(r"[0-9]+(?:st|nd|rd|th)?|[^\W\d_]+", re.UNICODE)
_EDITION_WORD = re.compile(
    r"(?:"
    r"[0-9]+(?:st|nd|rd|th)?|"
    r"deluxe|expanded|bonus|anniversary|edition|remaster(?:ed)?|reissue|"
    r"special|collector'?s?|super|version|remix(?:es)?|"
    r"instrumentals?|cappellas?|live|acoustic|unplugged|mono|stereo|"
    r"a|an|the|and|of"
    r")",
    re.IGNORECASE,
)


def _words(text: Any) -> list[str]:
    return _WORDS.findall(str(text or "").casefold())


def _album_core_tokens(title: Any) -> list[str]:
    """Название альбома без версии: «From Zero (Deluxe Edition)» → `from zero`."""
    words = _words(_PARENS.sub(" ", str(title or "")))
    while words and _EDITION_WORD.fullmatch(words[-1]):
        words.pop()
    return words


def _album_artist_tokens(raw: dict) -> list[str]:
    return _words((raw.get("artist") or {}).get("name"))


def _album_match_strength(
    query_words: list[str], album_words: list[str], artist_words: list[str]
) -> int:
    """0 — не альбомный запрос, 2 — версия/артист+альбом, 3 — точное название.

    Ядро названия должно совпасть с запросом целиком. Единственные исключения:
    в запросе после названия стоят только пометки версии («from zero deluxe»),
    либо перед названием стоит имя артиста («linkin park from zero»). Иначе
    «queen» цеплялось бы за альбом «Queen Budapest», а «from zero» — за
    одноимённую группу.
    """
    if not query_words or not album_words:
        return 0
    if album_words == query_words:
        return 3
    size = len(album_words)
    if query_words[:size] == album_words:
        tail = query_words[size:]
        if all(_EDITION_WORD.fullmatch(word) for word in tail):
            return 2
    if query_words[-size:] == album_words:
        head = query_words[:-size]
        if head and set(head) <= set(artist_words):
            return 2
    return 0


def _album_target(query: str, albums: list[dict]) -> dict | None:
    """Самый правдоподобный «этот запрос — название альбома» среди первых пяти.

    Первые пять — потому что дальше Deezer уже откровенно угадывает. Точное
    совпадение важнее версии; при равенстве выигрывает альбом, чьё сырое
    название начинается с запроса («from zero deluxe» → Deluxe Edition).
    """
    query_words = _words(query)
    if not query_words:
        return None
    best: tuple[tuple[int, int], dict] | None = None
    for raw in albums[:5]:
        strength = _album_match_strength(
            query_words, _album_core_tokens(raw.get("title")), _album_artist_tokens(raw)
        )
        if not strength:
            continue
        raw_words = _words(raw.get("title"))
        exact = 1 if raw_words[: len(query_words)] == query_words else 0
        score = (strength, exact)
        if best is None or score > best[0]:
            best = (score, raw)
    return best[1] if best else None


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


async def _album_family(
    db_path: Path, query: str, albums: list[dict]
) -> tuple[list[dict], list[dict]]:
    """Альбомы запроса одной семьёй + полный треклист главного.

    Возвращает (`альбомы`, `треки`). Если запрос не альбомный или Deezer не
    ответил на дополнительные запросы, отдаём то, что было: поиск не должен
    падать из-за необязательного улучшения.
    """
    target = _album_target(query, albums)
    if target is None:
        return [], []

    query_words = _words(query)
    target_id = str(target.get("id") or "")

    family: dict[str, dict] = {}
    artist = target.get("artist") or {}
    artist_id = str(artist.get("id") or "")
    if artist_id:
        try:
            owned = await deezer(f"/artist/{artist_id}/albums", {"limit": 100}, db_path)
        except CatalogError:
            owned = {}
        for raw in owned.get("data", []) or []:
            # В дискографии Deezer нет поля `artist` — подставляем владельца,
            # иначе карточка альбома останется без исполнителя.
            raw = {**raw, "artist": artist}
            if _album_match_strength(
                query_words, _album_core_tokens(raw.get("title")), _album_artist_tokens(raw)
            ):
                family[str(raw.get("id"))] = raw
    family.setdefault(target_id, target)

    primary = family[target_id]
    others = [raw for key, raw in family.items() if key != target_id]
    # Сначала сама пластинка, затем версии — от свежей к старой.
    others.sort(
        key=lambda raw: (str(raw.get("release_date") or ""), str(raw.get("id") or "")),
        reverse=True,
    )
    ordered = [primary] + others

    # В дискографии нет числа треков, а в выдаче поиска у части версий оно есть.
    # Забираем оттуда, чтобы карточка не показывала «0 треков».
    known = {str(raw.get("id") or ""): raw for raw in albums}
    for raw in ordered:
        source = known.get(str(raw.get("id") or "")) or {}
        if source.get("nb_tracks") is not None:
            raw["nb_tracks"] = source["nb_tracks"]

    try:
        detail = await deezer(f"/album/{target_id}", {}, db_path)
    except CatalogError:
        return ordered, []
    return ordered, _album_track_items(detail)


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

    raw_tracks = _merge(per_q_tracks)
    raw_albums = _merge(per_q_albums)
    artists = _merge(per_q_artists)

    family, album_tracks = await _album_family(db_path, query, raw_albums)
    family_ids = {str(raw.get("id") or "") for raw in family}
    albums = family + [raw for raw in raw_albums if str(raw.get("id") or "") not in family_ids]

    return {
        "query": query,
        # Полный треклист альбома — первым: искал альбом, получил альбом.
        "tracks": _dedup_by_id(album_tracks + [track_item(item) for item in raw_tracks]),
        "albums": [album_item(item) for item in albums],
        "artists": [artist_item(item) for item in artists],
    }


async def artist_with_albums(db_path: Path, artist_id: str) -> dict:
    artist = await deezer(f"/artist/{artist_id}", {}, db_path)
    albums = await deezer(f"/artist/{artist_id}/albums", {"limit": 50}, db_path)
    return {
        "artist": artist_item(artist),
        "albums": [album_item(item) for item in albums.get("data", [])],
    }


ARTIST_PAGE_TTL = 3600


async def artist_page(db_path: Path, artist_id: str) -> dict:
    """Экран артиста: вся дискография Deezer, топ, похожие + ensure в каталоге.

    Каждый источник деградирует отдельно: упавший топ или похожие не должны
    прятать дискографию. Если Deezer недоступен целиком, отдаём локальные
    альбомы артиста (как старый `getArtist`), а без локального артиста — ошибка.
    """
    import asyncio

    raw = str(artist_id or "").strip()
    if raw.startswith("ar_"):
        raw = raw[3:]
    local_id = f"ar_{raw}" if raw else str(artist_id or "")
    if not raw.isdigit():
        raise CatalogError(f"Artist not found: {artist_id}")

    results = await asyncio.gather(
        deezer(f"/artist/{raw}", {}, db_path, ttl=ARTIST_PAGE_TTL),
        deezer(f"/artist/{raw}/albums", {"limit": 100}, db_path, ttl=ARTIST_PAGE_TTL),
        deezer(f"/artist/{raw}/top", {"limit": 20}, db_path, ttl=ARTIST_PAGE_TTL),
        deezer(f"/artist/{raw}/related", {"limit": 8}, db_path, ttl=ARTIST_PAGE_TTL),
        return_exceptions=True,
    )
    artist_raw, albums_raw, top_raw, related_raw = [
        None if isinstance(result, Exception) else result for result in results
    ]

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
            first_error = next(
                (r for r in results if isinstance(r, Exception)),
                CatalogError(f"Artist not found: {artist_id}"),
            )
            raise CatalogError(str(first_error))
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
                SELECT al.id, al.name, al.year, al.artist_id,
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
        wave.persist_tracks(db_path, cards)
        top_cards = [wave.to_song(card) for card in cards]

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
