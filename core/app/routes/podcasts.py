"""API подкастов: каталог, карточки, избранное, прогресс и звук.

Отдельный от музыки набор ручек: эпизоды не попадают в `/api/likes`, волну,
поиск Deezer и статистику треков. Авторизация — общая (`current_user`), личные
данные привязаны к `user_id` из сессии, а не из тела/query.
"""

from __future__ import annotations

import mimetypes

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel

from .. import covers, podcasts
from ..db import connect
from ..subsonic import SubsonicError, current_user
from ..users import Principal

router = APIRouter()


def _error(message: str) -> JSONResponse:
    return JSONResponse(
        {"status": "failed", "error": message},
        media_type="application/json; charset=utf-8",
    )


class FavoriteBody(BaseModel):
    favorite: bool = True


class ProgressBody(BaseModel):
    episode_id: str = ""
    position_ms: object = 0
    duration_ms: object = None


_PASS_HEADERS = (
    "content-type",
    "content-length",
    "content-range",
    "accept-ranges",
    "etag",
    "last-modified",
)


@router.get("/podcasts/home")
async def podcasts_home(
    request: Request,
    force: bool = False,
    user: Principal = Depends(current_user),
) -> object:
    try:
        return await podcasts.home_shelves(
            request.app.state.settings.db_path, force=force
        )
    except podcasts.PodcastError as exc:
        return _error(str(exc))


@router.get("/podcasts/search")
async def podcasts_search(
    request: Request,
    q: str = "",
    limit: int = 25,
    user: Principal = Depends(current_user),
) -> object:
    query = q.strip()
    if not query:
        raise SubsonicError(10, "Required parameter is missing: q")
    try:
        return await podcasts.search_directory(
            request.app.state.settings.db_path, query, limit
        )
    except podcasts.PodcastError as exc:
        return _error(str(exc))


@router.get("/podcasts/favorites")
async def podcast_favorites(
    request: Request,
    user: Principal = Depends(current_user),
) -> object:
    return podcasts.favorites_page(
        request.app.state.settings.db_path, user.user_id
    )


@router.get("/podcasts/continue")
async def podcast_continue(
    request: Request,
    user: Principal = Depends(current_user),
) -> object:
    return podcasts.continue_page(
        request.app.state.settings.db_path, user.user_id
    )


@router.post("/podcasts/progress")
async def podcast_progress(
    request: Request,
    body: ProgressBody,
    user: Principal = Depends(current_user),
) -> object:
    if not body.episode_id.strip():
        raise SubsonicError(10, "Required parameter is missing: episode_id")
    try:
        with connect(request.app.state.settings.db_path) as conn:
            return podcasts.record_progress(
                conn,
                user.user_id,
                body.episode_id.strip(),
                body.position_ms,
                body.duration_ms,
            )
    except podcasts.PodcastNotFound:
        raise SubsonicError(70, "Выпуск не найден") from None
    except podcasts.PodcastError as exc:
        return _error(str(exc))


@router.delete("/podcasts/progress/{episode_id}")
async def podcast_dismiss_progress(
    request: Request,
    episode_id: str,
    user: Principal = Depends(current_user),
) -> object:
    """Убрать выпуск из «Дослушать»: сбросить личный прогресс выпуска."""
    try:
        with connect(request.app.state.settings.db_path) as conn:
            removed = podcasts.dismiss_progress(conn, user.user_id, episode_id)
    except podcasts.PodcastNotFound:
        raise SubsonicError(70, "Выпуск не найден") from None
    except podcasts.PodcastError as exc:
        return _error(str(exc))
    return {"status": "ok", "episode_id": episode_id, "removed": removed}


@router.get("/podcasts/episodes/{episode_id}/stream")
async def podcast_stream(
    request: Request,
    episode_id: str,
    fallback: bool = False,
    proxy: bool = False,
    user: Principal = Depends(current_user),
) -> object:
    """Звук выпуска: 302 на enclosure по умолчанию или прокси с Range по proxy=1."""
    db_path = request.app.state.settings.db_path
    try:
        if fallback and not proxy:
            url = await podcasts.episode_audio_url(db_path, episode_id)
            return RedirectResponse(url, status_code=302)
        upstream = await podcasts.open_episode_audio(
            db_path, episode_id, request.headers.get("range")
        )
    except podcasts.PodcastNotFound:
        raise SubsonicError(70, "Выпуск не найден") from None
    except podcasts.PodcastError as exc:
        raise SubsonicError(70, str(exc)) from None

    passthrough = {
        key: upstream.headers[key]
        for key in _PASS_HEADERS
        if key in upstream.headers
    }

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()

    return StreamingResponse(
        body(),
        status_code=upstream.status_code,
        headers=passthrough,
        media_type=passthrough.get("content-type") or "audio/mpeg",
    )


@router.post("/podcasts/{show_id}/favorite")
async def podcast_set_favorite(
    request: Request,
    show_id: str,
    body: FavoriteBody,
    user: Principal = Depends(current_user),
) -> object:
    try:
        with connect(request.app.state.settings.db_path) as conn:
            favorite = podcasts.set_favorite(
                conn, user.user_id, show_id, bool(body.favorite)
            )
    except podcasts.PodcastNotFound:
        raise SubsonicError(70, "Подкаст не найден") from None
    except podcasts.PodcastError as exc:
        return _error(str(exc))
    return {"status": "ok", "show_id": show_id, "favorite": favorite}


@router.get("/podcasts/{show_id}/cover")
async def podcast_cover(
    request: Request,
    show_id: str,
    user: Principal = Depends(current_user),
) -> object:
    """Обложка шоу: URL берём только из БД и качаем через общий кэш обложек."""
    settings = request.app.state.settings
    with connect(settings.db_path) as conn:
        row = conn.execute(
            "SELECT cover_url FROM podcast_shows WHERE id = ?", (show_id,)
        ).fetchone()
    cover = row["cover_url"] if row else None
    if not cover:
        return Response(status_code=404)
    try:
        await podcasts.validate_public_https_url(cover)
    except podcasts.PodcastError:
        return Response(status_code=404)
    try:
        path = await covers.get_or_fetch(
            settings.covers_dir, cover, settings.covers_max_mb * 1024 * 1024
        )
    except covers.CoverError:
        return Response(status_code=404)
    media_type = mimetypes.guess_type(str(path))[0] or "image/jpeg"
    if not media_type.startswith("image/"):
        media_type = "image/jpeg"
    return FileResponse(
        path,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=604800"},
    )


@router.get("/podcasts/{show_id}")
async def podcast_show(
    request: Request,
    show_id: str,
    force: bool = False,
    limit: int | None = None,
    offset: int = 0,
    user: Principal = Depends(current_user),
) -> object:
    try:
        return await podcasts.show_detail(
            request.app.state.settings.db_path,
            user.user_id,
            show_id,
            force=force,
            limit=limit,
            offset=offset,
        )
    except podcasts.PodcastNotFound:
        raise SubsonicError(70, "Подкаст не найден") from None
    except podcasts.PodcastError as exc:
        return _error(str(exc))
