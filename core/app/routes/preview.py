"""Прокси 30-секундных превью Deezer.

Deezer отдаёт `preview` с `hdnea`-токеном примерно на 15 минут. Кэшировать этот
URL на час нельзя: к моменту клика он уже мертв и CDN отвечает 403. Поэтому
трек разрешается по Deezer id с коротким кэшем, а аудио идёт через сервер:
клиент не зависит ни от срока токена, ни от того, доступен ли CDN из его сети.

Аудио здесь только транзитное: на диск ничего не оседает.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from .. import catalog
from ..subsonic import SubsonicError

router = APIRouter()

DEEZER_ID = re.compile(r"^\d{1,20}$")
CDN_SUFFIX = ".dzcdn.net"
TIMEOUT = httpx.Timeout(10.0, read=None)
PASS_THROUGH = (
    "content-type",
    "content-length",
    "content-range",
    "accept-ranges",
    "etag",
    "last-modified",
)


def allowed(url: str) -> bool:
    """Только https и только CDN Deezer: иначе это открытый прокси."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and (parts.hostname or "").endswith(CDN_SUFFIX)


async def _open_preview(url: str, headers: dict[str, str]):
    """Открывает поток с CDN. Вынесено, чтобы тесты подменяли сеть."""
    client = httpx.AsyncClient(timeout=TIMEOUT)
    request = client.build_request("GET", url, headers=headers)
    try:
        upstream = await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        raise SubsonicError(0, f"preview недоступен: {exc}") from exc
    return client, upstream


@router.get("/preview")
async def preview(request: Request, track_id: str) -> object:
    """Свежий токен по Deezer id и поток аудио через сервер."""
    if not DEEZER_ID.match(track_id):
        raise SubsonicError(10, "preview: нужен числовой Deezer track_id")

    try:
        url = await catalog.track_preview(request.app.state.settings.db_path, track_id)
    except catalog.CatalogError as exc:
        raise SubsonicError(0, f"каталог недоступен: {exc}") from exc

    if not url or not allowed(url):
        raise SubsonicError(70, "preview недоступен")

    # Range для 30-секундного превью не нужен: отдаём целый файл. Некоторые
    # браузеры застревают на 206 с полным диапазоном и не начинают играть.
    client, upstream = await _open_preview(url, {})
    if upstream.status_code >= 400:
        await upstream.aclose()
        await client.aclose()
        raise SubsonicError(70, f"preview ответил {upstream.status_code}")

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    passthrough = {key: upstream.headers[key] for key in PASS_THROUGH if key in upstream.headers}
    return StreamingResponse(
        body(),
        status_code=upstream.status_code,
        headers=passthrough,
        media_type=passthrough.get("content-type"),
    )
