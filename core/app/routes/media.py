"""Аудио и обложки.

Звук отдаёт серверный источник: `/rest/stream` и `/rest/download` используют
ту же логику, что `/api/stream` (`player._play_from_source`). Клиенты нового
образца с `fallback=1` получают HitMo 302-м на CDN; если CDN не открылся,
клиент повторяет запрос с `&proxy=1` — тогда поток идёт через VPS. YouTube
всегда проксируется: его ссылка привязана к IP сервера.

На VPS файлы не хранятся и не скачиваются на диск.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import FileResponse, RedirectResponse

from .. import covers
from ..db import connect
from ..subsonic import SubsonicError, current_user
from ..tracks import resolve_track_id
from ..users import Principal

router = APIRouter()

# Домены, обложки с которых сервер скачивает сам. Список узкий осознанно:
# `getCoverArt` с произвольным адресом — это открытый прокси картинок на слабом VPS.
COVER_HOSTS = ("dzcdn.net",)


async def _serve(request: Request, track_id: str, endpoint: str) -> object:
    """Звук трека из серверного источника.

    `endpoint` сохранён в сигнатуре для читаемости вызова: `stream` и `download`
    сейчас идут одним путём — аудио отдаёт источник, а не файл на сервере.
    """
    with connect(request.app.state.settings.db_path) as conn:
        track_id = resolve_track_id(conn, track_id)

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
    try:
        return await player._play_from_source(
            request, track_id, redirect=hybrid_capable and not proxied
        )
    except SubsonicError:
        # CacheWriter принимает обычный ответ Subsonic 200 с JSON за начало песни.
        if params.get("prefetch") == "1":
            return Response(status_code=503, headers={"Cache-Control": "no-store"})
        raise


@router.get("/stream.view")
@router.get("/stream")
async def stream(
    request: Request, id: str | None = None, user: Principal = Depends(current_user)
) -> object:
    if not id:
        raise SubsonicError(10, "Required parameter is missing: id")
    return await _serve(request, id, "stream")


@router.get("/download.view")
@router.get("/download")
async def download(
    request: Request, id: str | None = None, user: Principal = Depends(current_user)
) -> object:
    if not id:
        raise SubsonicError(10, "Required parameter is missing: id")
    return await _serve(request, id, "download")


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
