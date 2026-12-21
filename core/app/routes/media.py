"""Аудио и обложки.

Три пути, по порядку: файл на своём ПК (через обратный SSH-туннель узла),
серверный источник с 302 на CDN или прокси.

- `/rest/stream` и `/rest/download` с `fallback=1` (клиенты 0.1.50+) отдают
  HitMo 302-м на CDN (трафик мимо VPS, E0); если CDN не открылся, клиент
  повторяет запрос с `&proxy=1` — поток проксируется через VPS. Старые клиенты
  без `fallback=1` проксируются по умолчанию для совместимости. YouTube-адрес
  всегда проксируется (привязан к IP сервера).
- ПК-держатель (v1) остаётся первым: если файл уже лежит дома, искать в
  интернете нечего. На VPS ничего не оседает на диск.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse

from .. import covers
from ..db import connect
from ..sharing import visible_peer_condition
from ..subsonic import SubsonicError, current_user, fail
from ..tracks import resolve_track_id
from ..users import Principal

router = APIRouter()

log = logging.getLogger("dmu.core.media")

# Домены, обложки с которых сервер скачивает сам. Список узкий осознанно:
# `getCoverArt` с произвольным адресом — это открытый прокси картинок на слабом VPS.
COVER_HOSTS = ("dzcdn.net",)

PASS_THROUGH_HEADERS = (
    "content-type",
    "content-length",
    "content-range",
    "accept-ranges",
    "etag",
    "last-modified",
)

# Соединение с туннелем ПК. Мёртвый туннель не отвечает вообще, а `timeout=None`
# держал такой запрос 21 с на Windows и до 127 с на Linux — для телефона это
# «зависло». Чтение оставляем без лимита: трек играет минутами, обрывать поток
# по времени нельзя.
CONNECT_TIMEOUT = 3.0
UPSTREAM_TIMEOUT = httpx.Timeout(
    connect=CONNECT_TIMEOUT, read=None, write=CONNECT_TIMEOUT, pool=CONNECT_TIMEOUT
)

# Сколько ждём ПК, прежде чем честно сказать клиенту «не ответил». Тот же лимит
# у `/api/stream` (см. `player.PEER_TIMEOUT`): один сервер не должен вести себя
# по-разному с браузером и с Subsonic-клиентом.
PEER_TIMEOUT = 5.0

# Формат времени в `peers.last_seen` — как в остальной базе: текст UTC.
_SQL_TIME = "%Y-%m-%d %H:%M:%S"

# Коды «ПК сейчас не отдаст»: файла ни у кого нет (70) или туннель не поднялся
# (0). Это повод идти в интернет-источник. Код 50 («файл у чужого закрытого
# узла») сюда не входит: чужую приватную библиотеку в интернете не ищем.
SOURCE_FALLBACK_CODES = frozenset({0, 70})


@dataclass(frozen=True)
class MediaRoute:
    """Куда идти за файлом и чей это узел.

    `fallback=True` — адрес из `DMU_TUNNEL_URL`, то есть «старый» единственный
    туннель сервиса. Он допустим только для своего узла: это тот же ПК, что и
    раньше, и поведение одно-пользовательской установки не меняется.
    """

    tunnel_url: str
    peer_id: str | None = None
    fallback: bool = False


def _route_for_peer(row) -> MediaRoute | None:
    """Туннель узла в виде адреса, по которому сервер пойдёт сам."""
    if row["tunnel_url"]:
        return MediaRoute(tunnel_url=row["tunnel_url"].rstrip("/"), peer_id=row["id"])
    if row["tunnel_port"]:
        # Пришёл только порт: адрес всё равно loopback VPS, см. network.py.
        return MediaRoute(
            tunnel_url=f"http://127.0.0.1:{row['tunnel_port']}", peer_id=row["id"]
        )
    return None


def _resolve_route(conn, settings, track_id: str, user_id: str) -> MediaRoute:
    """Чей ПК отдаст файл этого трека.

    Порядок предпочтения — свой узел с файлом, разрешённый чужой узел,
    `DMU_TUNNEL_URL`. Смысл в том, что «есть blob» больше не значит «можно
    скачать»: blob без держателя — это файл, которого сейчас нет ни у кого
    (например, задание отработало, а узел ещё не отчитался).

    Файл бывает не один (качества, версии): берём любой, который держит
    разрешённый узел, а внутри — самое свежее «я тут».
    """
    track_id = resolve_track_id(conn, track_id)
    track = conn.execute("SELECT id FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if track is None:
        raise SubsonicError(70, f"Song not found: {track_id}")

    hashes = [
        row["hash"]
        for row in conn.execute("SELECT hash FROM track_blobs WHERE track_id = ?", (track_id,))
    ]
    if not hashes:
        raise SubsonicError(70, "Track is still queued for download")

    placeholders = ",".join("?" * len(hashes))
    # Пульс воркера приходит раз в 20 с, TTL по умолчанию 180 с. Узел, который
    # молчит дольше, считается выключенным: иначе каждый клик ждёт его мёртвый
    # туннель до 5 с, и человек видит «ищу трек…» из-за ПК, выключенного неделю.
    since = (
        dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=settings.peer_ttl_seconds)
    ).strftime(_SQL_TIME)

    # Сколько **живых** узлов держат файл вообще — нужно, чтобы отличить
    # «сейчас никто не отдаст» (код 70) от «держат, но не для тебя» (код 50).
    total = conn.execute(
        f"SELECT COUNT(DISTINCT pb.peer_id) AS n FROM peer_blobs pb "
        f"JOIN peers p ON p.id = pb.peer_id "
        f"WHERE pb.hash IN ({placeholders}) AND p.last_seen >= ?",
        (*hashes, since),
    ).fetchone()["n"]

    visible, visible_params = visible_peer_condition(user_id)
    rows = conn.execute(
        f"""
        SELECT p.id, p.user_id, p.tunnel_url, p.tunnel_port, p.last_seen
          FROM peer_blobs pb
          JOIN peers p ON p.id = pb.peer_id
         WHERE pb.hash IN ({placeholders})
           AND p.last_seen >= ?
           AND {visible}
         ORDER BY (p.user_id = ?) DESC,
                  (p.tunnel_url IS NOT NULL OR p.tunnel_port IS NOT NULL) DESC,
                  p.last_seen DESC
         LIMIT 8
        """,
        (*hashes, since, *visible_params, user_id),
    ).fetchall()
    if not rows:
        if total:
            # Файл известен, но держат его только чужие закрытые узлы.
            raise SubsonicError(50, "Track belongs to another user's library")
        raise SubsonicError(70, "No peer holds this file: nothing to proxy to")

    # Свой узел в приоритете: своя копия файла — это своя библиотека. Порядок
    # ровно тот, что зафиксирован в decisions: свой пир → разрешённый чужой →
    # `DMU_TUNNEL_URL`. Поэтому фоллбэк проверяется до чужих узлов, а не после.
    own = [row for row in rows if row["user_id"] == user_id]
    for row in own:
        route = _route_for_peer(row)
        if route is not None:
            return route

    if own:
        # Свой узел без туннеля: единственный адрес, который был раньше.
        # Одно-пользовательская установка и старый воркер работают как прежде.
        return MediaRoute(tunnel_url=settings.tunnel_url.rstrip("/"), fallback=True)

    for row in rows:
        route = _route_for_peer(row)
        if route is not None:
            return route

    raise SubsonicError(50, "Track is on another user's PC without a direct tunnel")


def _track_route(request: Request, track_id: str, user_id: str) -> MediaRoute:
    """Единственная точка решения «чей ПК отдаёт файл».

    Раньше здесь была проверка «файл вообще существует и его держат не только
    чужие закрытые узлы», а проксирование всегда шло в один `DMU_TUNNEL_URL`.
    Теперь проверка и адрес — одно решение: если разрешённого держателя нет,
    идти некуда, и это честная ошибка, а не чужая библиотека.
    """
    settings = request.app.state.settings
    with connect(settings.db_path) as conn:
        return _resolve_route(conn, settings, track_id, user_id)


async def _open_upstream(tunnel_url: str, url_path: str, headers: dict[str, str]):
    """Открывает поток с ПК через туннель. Вынесено, чтобы тесты могли подменить."""
    client = httpx.AsyncClient(timeout=UPSTREAM_TIMEOUT)
    request = client.build_request("GET", f"{tunnel_url}{url_path}", headers=headers)
    try:
        upstream = await client.send(request, stream=True)
    except BaseException as exc:
        # `BaseException`, а не `HTTPError`: таймаут маршрута отменяет попытку
        # через `CancelledError`, и клиент иначе остался бы открытым.
        await client.aclose()
        if isinstance(exc, httpx.HTTPError):
            raise SubsonicError(0, f"PC is offline or tunnel is down: {exc}") from exc
        raise
    return client, upstream


async def _proxy(request: Request, track_id: str, endpoint: str, user: Principal):
    settings = request.app.state.settings
    with connect(settings.db_path) as conn:
        track_id = resolve_track_id(conn, track_id)
    route = _track_route(request, track_id, user.user_id)

    headers: dict[str, str] = {}
    if range_header := request.headers.get("range"):
        headers["range"] = range_header

    client, upstream = await _open_upstream(
        route.tunnel_url, f"/{endpoint}/{track_id}", headers
    )

    if upstream.status_code >= 400:
        await upstream.aclose()
        await client.aclose()
        raise SubsonicError(0, f"PC answered {upstream.status_code} for {track_id}")

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    passthrough = {
        key: upstream.headers[key]
        for key in PASS_THROUGH_HEADERS
        if key in upstream.headers
    }
    return StreamingResponse(
        body(),
        status_code=upstream.status_code,
        headers=passthrough,
        media_type=passthrough.get("content-type"),
    )


async def _serve(request: Request, track_id: str, endpoint: str, user: Principal) -> object:
    """Звук из своего ПК, а если его сейчас нет — из серверного источника.

    Subsonic-клиенты (Tempus и любые сторонние) ходят только по `/rest`, поэтому
    без этого отката телефон играл бы лишь то, что уже лежит на домашнем ПК.
    Порядок тот же, что у `/api/stream`, иначе сервер вёл бы себя по-разному с
    браузером и с приложением.
    """
    settings = request.app.state.settings
    with connect(settings.db_path) as conn:
        track_id = resolve_track_id(conn, track_id)
    try:
        return await asyncio.wait_for(
            _proxy(request, track_id, endpoint, user), timeout=PEER_TIMEOUT
        )
    except TimeoutError:
        log.debug("трек %s: туннель не ответил за %.1f с, идём в источник", track_id, PEER_TIMEOUT)
    except SubsonicError as exc:
        if exc.code not in SOURCE_FALLBACK_CODES:
            raise
        log.debug("трек %s: ПК не отдаёт (%s), идём в источник", track_id, exc.code)

    # Импорт внутри: `player` сам импортирует `media` — на уровне модуля был бы цикл.
    from . import player

    # Гибрид: клиенты нового образца присылают `fallback=1` и по умолчанию
    # получают HitMo 302-м на CDN (трафик мимо VPS); если CDN не открылся,
    # клиент повторяет запрос с `&proxy=1` — тогда поток идёт через сервер.
    # Старые клиенты без `fallback=1` остаются на прокси, чтобы обновление не
    # ломало им воспроизведение; Tempus/DSub тоже проксируются.
    params = request.query_params
    truthy = {"1", "true", "yes"}
    proxied = (params.get("proxy") or "").strip().lower() in truthy
    hybrid_capable = (params.get("fallback") or "").strip().lower() in truthy
    return await player._play_from_source(
        request, track_id, redirect=hybrid_capable and not proxied
    )


@router.get("/stream.view")
@router.get("/stream")
async def stream(
    request: Request, id: str | None = None, user: Principal = Depends(current_user)
) -> object:
    if not id:
        raise SubsonicError(10, "Required parameter is missing: id")
    return await _serve(request, id, "stream", user)


@router.get("/download.view")
@router.get("/download")
async def download(
    request: Request, id: str | None = None, user: Principal = Depends(current_user)
) -> object:
    if not id:
        raise SubsonicError(10, "Required parameter is missing: id")
    return await _serve(request, id, "download", user)


def _catalog_cover(url: str) -> bool:
    """Это ссылка на обложку каталога (Deezer CDN), а не что угодно из интернета.

    Только https: по http тот же хост подделать проще (DNS, прозрачный прокси),
    а обложка с чужого адреса — это ещё и чужой трафик через наш VPS.
    """
    if not url.startswith("https://"):
        return False
    host = (urlsplit(url).hostname or "").casefold()
    if not host:
        return False
    return any(host == domain or host.endswith(f".{domain}") for domain in COVER_HOSTS)


@router.get("/getCoverArt.view")
@router.get("/getCoverArt")
async def get_cover_art(request: Request, id: str | None = None, size: int | None = None) -> object:
    """Обложка отдаётся сервером из собственного кэша: трек качать не нужно.

    Первый запрос скачивает картинку из каталога, дальше она лежит на VPS.
    `id` может быть и ссылкой на обложку каталога: у треков «волны» и похожих
    песен альбома в библиотеке ещё нет, а картинку клиент просит по `coverArt`.

    Ошибки — **404, а не 200 с конвертом**, как у остального Subsonic. Причина
    бытовая: загрузчики картинок (Coil в клиенте) считают 2xx успехом и кладут
    ответ в дисковый кэш. 200 с JSON внутри превращался в «битую картинку»,
    закэшированную навсегда: сервер потом чинился, а у человека плитки так и
    оставались пустыми. 404 не кэшируется, и следующий показ честно пробует ещё.
    """
    if not id:
        return Response(status_code=404)

    if id.startswith(("http://", "https://")):
        # Ссылку принимаем только от каталога: иначе сервер стал бы открытым
        # прокси картинок, который ещё и ест наш диск.
        cover = id if _catalog_cover(id) else None
    else:
        with connect(request.app.state.settings.db_path) as conn:
            row = conn.execute(
                """
                SELECT cover_art FROM (
                    SELECT 0 AS pref, cover_art FROM albums WHERE id = ?
                    UNION ALL
                    SELECT 1, cover_art FROM albums WHERE id = (
                        SELECT album_id FROM tracks WHERE id = ?
                    )
                    -- Обложки артиста у каталога нет; берём обложку его самого
                    -- свежего альбома, чтобы список артистов не был решёткой
                    -- пустых плиток.
                    UNION ALL
                    SELECT 2, cover_art FROM (
                        SELECT cover_art FROM albums
                         WHERE artist_id = ? AND cover_art IS NOT NULL
                         ORDER BY created_at DESC LIMIT 1
                    )
                )
                WHERE cover_art IS NOT NULL
                ORDER BY pref
                LIMIT 1
                """,
                (id, id, id),
            ).fetchone()
        cover = row["cover_art"] if row else None

    if not cover:
        return Response(status_code=404)

    if not cover.startswith(("http://", "https://")):
        # Локальный файл или идентификатор — пока не поддерживаем, честно говорим.
        return Response(status_code=404)

    settings = request.app.state.settings
    try:
        path = await covers.get_or_fetch(
            settings.covers_dir, cover, settings.covers_max_mb * 1024 * 1024
        )
    except covers.CoverError:
        # Каталог не отдал картинку — пусть клиент сходит по ссылке сам.
        return RedirectResponse(cover, status_code=302)

    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=604800"})


__all__ = ["router", "fail"]
