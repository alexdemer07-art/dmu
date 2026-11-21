"""Полный трек: `/api/play` (карточка) и `/api/stream/{track_id}` (звук).

Порядок выдачи — как в архитектуре: узел-держатель файла (ПК) → серверный
источник → честная ошибка. Клиент не выбирает: он просит трек, сервер сам
знает, у кого файл и жив ли источник.

Серверный источник — `sources.resolve`: он синхронный и держит `threading.Lock`
(на 1 vCPU одновременно ищется один трек), поэтому вызывается только через
`asyncio.to_thread`. Прямой вызов повесил бы event loop вместе с `/healthz`.

Аудио транзитное: байты идут источник → сервер → устройство и на диск не
попадают. Прямая ссылка привязана к IP сервера, поэтому клиенту она не
отдаётся — только через этот прокси.
"""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import urljoin

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from .. import sources
from ..db import connect
from ..subsonic import SubsonicError, current_user
from ..tracks import TrackCard, ensure_track
from ..users import Principal
from . import media

router = APIRouter()

log = logging.getLogger("dmu.core.player")

TIMEOUT = httpx.Timeout(10.0, read=None)
# Сколько редиректов источника проходим вручную. HitMo уводит mp3 на CDN, то
# есть минимум один; больше трёх — это уже петля или чужая подстава.
MAX_REDIRECTS = 3
# Ответы источника, после которых ссылка считается протухшей.
STALE_STATUSES = frozenset({403, 404, 410})
# Коды `media`, которые означают «ПК сейчас не отдаст»: файла нет, он у чужого
# закрытого узла, или туннель не поднялся. Всё это повод идти в интернет.
NO_PEER_CODES = frozenset({0, 50, 70})
PASS_THROUGH = media.PASS_THROUGH_HEADERS
# Сколько ждём ПК, прежде чем идти в интернет. Туннель может быть мёртвым, но
# «висит» он минутами: телефон не должен всё это время смотреть на «ищу трек…».
# Читать поток этот лимит не ограничивает — только попытку начать.
PEER_TIMEOUT = 5.0


@router.post("/play")
def play(request: Request, card: TrackCard, user: Principal = Depends(current_user)) -> object:
    """Заводит карточку в каталог и говорит, где взять звук.

    Лайк и задание на скачивание здесь не появляются: «играть» и «сохранить» —
    разные намерения, и прослушивание не должно наполнять библиотеку.
    """
    with connect(request.app.state.settings.db_path) as conn:
        track = ensure_track(conn, card)
    return {"status": "ok", "track_id": track, "stream": f"/api/stream/{track}"}


async def _resolve_source(settings, track: str) -> sources.Stream:
    """Прямая ссылка с сервера: артист и название берутся из каталога.

    `sources.resolve` синхронный (семафор + подпроцесс `yt-dlp`), поэтому уходит
    в поток: иначе один поиск останавливает все запросы, включая `/healthz`.
    """
    with connect(settings.db_path) as conn:
        row = conn.execute(
            "SELECT t.title, COALESCE(a.name, '') AS artist, t.duration FROM tracks t "
            "LEFT JOIN artists a ON a.id = t.artist_id WHERE t.id = ?",
            (track,),
        ).fetchone()
    if row is None:
        raise SubsonicError(70, f"Song not found: {track}")

    try:
        return await asyncio.to_thread(
            sources.resolve,
            settings.db_path,
            track,
            row["artist"],
            row["title"],
            row["duration"],
            mirrors=settings.hitmo_mirrors,
            cdn=settings.hitmo_cdn,
        )
    except sources.SourceError:
        raise SubsonicError(70, f"Источник не найден: {track}") from None


async def _open_source(url: str, headers: dict[str, str]):
    """Открывает поток с источника. Отдельная функция: тесты подменяют сеть."""
    client = httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
    try:
        request = client.build_request("GET", url, headers=headers)
        upstream = await client.send(request, stream=True)
    except BaseException as exc:
        # `BaseException`, а не `HTTPError`: `asyncio.wait_for` отменяет попытку
        # пира через `CancelledError`, и клиент иначе остался бы открытым.
        await client.aclose()
        if isinstance(exc, httpx.HTTPError):
            # Текст httpx содержит полный подписанный URL — клиенту только тип.
            raise SubsonicError(0, f"источник недоступен: {type(exc).__name__}") from exc
        raise
    return client, upstream


async def _follow(url: str, headers: dict[str, str], settings) -> tuple[object, object]:
    """Идёт за источником вручную и проверяет **каждый** хост по пути.

    `follow_redirects=True` здесь был бы открытым прокси: источник (или тот, кто
    им притворился) увёл бы сервер на любой адрес, и мы бы честно его отдали.
    """
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        if not sources.allowed_host(
            current, mirrors=settings.hitmo_mirrors, cdn=settings.hitmo_cdn
        ):
            raise SubsonicError(70, "Источник предложил адрес вне allowlist")
        client, upstream = await _open_source(current, headers)
        if upstream.status_code not in (301, 302, 303, 307, 308):
            return client, upstream

        location = upstream.headers.get("location")
        await upstream.aclose()
        await client.aclose()
        if not location:
            raise SubsonicError(70, "Источник ответил редиректом без адреса")
        current = urljoin(current, location)

    raise SubsonicError(70, "Источник зациклил редиректы")


def _stream_response(upstream) -> StreamingResponse:
    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()

    passthrough = {key: upstream.headers[key] for key in PASS_THROUGH if key in upstream.headers}
    return StreamingResponse(
        body(),
        status_code=upstream.status_code,
        headers=passthrough,
        media_type=passthrough.get("content-type"),
    )


async def _play_from_source(request: Request, track: str) -> object:
    settings = request.app.state.settings
    headers: dict[str, str] = {}
    if range_header := request.headers.get("range"):
        headers["range"] = range_header

    found = await _resolve_source(settings, track)
    client, upstream = await _follow(found.url, headers, settings)

    if upstream.status_code in STALE_STATUSES:
        # Ссылка была живой по сроку, но источник её не признал: забываем и
        # разрешаем ровно один раз. Второй отказ — это уже «источника нет».
        await upstream.aclose()
        await client.aclose()
        sources.invalidate(settings.db_path, track, found.provider)
        found = await _resolve_source(settings, track)
        client, upstream = await _follow(found.url, headers, settings)

    if upstream.status_code >= 400:
        await upstream.aclose()
        await client.aclose()
        raise SubsonicError(70, f"Источник ответил {upstream.status_code}")

    return _stream_response(upstream)


@router.get("/stream/{track_id}")
async def stream(
    request: Request, track_id: str, user: Principal = Depends(current_user)
) -> object:
    """Звук трека: сначала ПК-держатель, потом серверный источник.

    ПК отдаёт через свой туннель (`media._proxy`), и тогда сервер вообще ничего
    не ищет. Если держателя нет или туннель не поднялся — идём за источником.
    """
    try:
        return await asyncio.wait_for(
            media._proxy(request, track_id, "stream", user), timeout=PEER_TIMEOUT
        )
    except TimeoutError:
        # Туннель не ответил за отведённое время: ПК для нас сейчас выключен.
        log.debug("трек %s: ПК не ответил за %.1f с, берём серверный источник", track_id, PEER_TIMEOUT)
    except SubsonicError as exc:
        if exc.code not in NO_PEER_CODES:
            raise
        log.debug("трек %s: ПК не отдаёт (%s), берём серверный источник", track_id, exc.code)

    return await _play_from_source(request, track_id)


__all__ = ["router"]
