"""Яндекс Музыка: забрать лайки и плейлисты по токену.

Токен живёт только внутри запроса и никогда не сохраняется в БД. Наружу отдаются
только строки «Артист - Название», дальше их ищет каталог.
"""

from __future__ import annotations

import httpx

API = "https://api.music.yandex.net"
TIMEOUT = 20
MAX_PLAYLISTS = 20


class YandexError(Exception):
    """Токен не подошёл или Яндекс недоступен."""


async def _get(path: str, token: str) -> dict:
    headers = {"Authorization": f"OAuth {token}"}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.get(f"{API}{path}", headers=headers)
    except httpx.HTTPError as exc:
        raise YandexError(f"Яндекс недоступен: {exc}") from exc

    if response.status_code in (401, 403):
        raise YandexError("Токен не подошёл или истёк")
    if response.status_code == 404:
        raise YandexError("Нет такого пользователя или плейлиста")
    if response.status_code >= 400:
        raise YandexError(f"Яндекс ответил {response.status_code}")

    payload = response.json()
    if not isinstance(payload, dict) or "result" not in payload:
        raise YandexError("Неожиданный ответ Яндекса")
    return payload["result"]


def _line_from_track(track: dict) -> str | None:
    title = (track.get("title") or "").strip()
    artists = track.get("artists") or []
    artist = ", ".join(a.get("name", "").strip() for a in artists if a.get("name"))
    if not title or not artist:
        return None
    return f"{artist} - {title}"


async def _get_public(path: str) -> dict:
    """Публичный запрос без токена: чарты Яндекса доступны анонимно."""
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.get(
                f"{API}{path}", headers={"User-Agent": "dmu/1.0"}
            )
    except httpx.HTTPError as exc:
        raise YandexError(f"Яндекс недоступен: {exc}") from exc

    if response.status_code >= 400:
        raise YandexError(f"Яндекс ответил {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise YandexError("Яндекс вернул не JSON") from exc
    if not isinstance(payload, dict) or "result" not in payload:
        raise YandexError("Неожиданный ответ Яндекса")
    return payload["result"]


async def chart_tracks(limit: int = 100) -> list[str]:
    """Чарт России из публичного лендинга Яндекса: строки «Артист - Название».

    Меню лендинга по умолчанию — «Россия»; мирового чарта у Яндекса без
    параметра не отдаём (мир берётся из Deezer). Несовпавших в Deezer треков
    здесь ещё нет — это работа `charts.fetch_russia`.
    """
    landing = await _get_public("/landing3/chart")
    chart = landing.get("chart") or {}
    uid = chart.get("uid")
    kind = chart.get("kind")
    if uid is None or kind is None:
        raise YandexError("В чарте Яндекса нет uid/kind")
    playlist = await _get_public(f"/users/{uid}/playlists/{kind}")
    lines: list[str] = []
    for item in playlist.get("tracks") or []:
        track = item.get("track") or item
        if not isinstance(track, dict):
            continue
        line = _line_from_track(track)
        if line:
            lines.append(line)
        if len(lines) >= limit:
            break
    return lines[:limit]


async def account_uid(token: str) -> str:
    result = await _get("/account/status", token)
    uid = (result.get("account") or {}).get("uid")
    if uid is None:
        raise YandexError("Не удалось получить uid аккаунта")
    return str(uid)


async def liked_tracks(token: str, limit: int = 1000) -> list[str]:
    uid = await account_uid(token)
    lines: list[str] = []
    offset = 0
    page = 100
    while len(lines) < limit:
        result = await _get(
            f"/users/{uid}/likes/tracks?limit={page}&offset={offset}", token
        )
        library = result.get("library") or {}
        items = library.get("tracks") or []
        if not items:
            break
        for item in items:
            line = _line_from_track(item.get("track") or {})
            if line:
                lines.append(line)
        offset += len(items)
        if len(items) < page:
            break
    return lines[:limit]


async def playlist_tracks(token: str, limit: int = 2000) -> list[str]:
    uid = await account_uid(token)
    playlists = await _get(f"/users/{uid}/playlists/list", token)
    lines: list[str] = []
    for playlist in playlists[:MAX_PLAYLISTS]:
        kind = playlist.get("kind")
        if kind is None:
            continue
        try:
            full = await _get(f"/users/{uid}/playlists/{kind}", token)
        except YandexError:
            continue
        for item in full.get("tracks") or []:
            track = item.get("track") or item
            line = _line_from_track(track)
            if line:
                lines.append(line)
        if len(lines) >= limit:
            break
    return lines[:limit]


async def export_lines(
    token: str, include_playlists: bool = True, limit: int | None = None
) -> list[str]:
    """Все строки одним списком, без дублей и с сохранением порядка.

    `limit` — сколько строк нужно на самом деле: импорт одним действием берёт
    максимум 60, и тогда не нужно выкачивать все плейлисты, чтобы их отбросить.
    """
    cap = None if limit is None else max(1, limit)
    lines = await liked_tracks(token, 1000 if cap is None else cap)
    if include_playlists and (cap is None or len(lines) < cap):
        lines.extend(await playlist_tracks(token, 2000 if cap is None else cap))
    seen: set[str] = set()
    unique: list[str] = []
    for line in lines:
        key = line.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(line)
    return unique[:cap] if cap is not None else unique
