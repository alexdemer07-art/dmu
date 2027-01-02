"""Наш собственный API поверх Subsonic: каталог, лайки и импорт.

Авторизация та же, что у Subsonic: `u` + (`p` | `t`+`s`) в query string.
Всё личное — лайки и история — пишется от имени того, кто пришёл.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import artist_prefs, catalog, home, importer, wave, yandex
from ..db import connect
from ..subsonic import SubsonicError, current_user
from .. import reactions
from ..tracks import TrackCard, ensure_track, resolve_track_id
from ..users import Principal
from . import player

router = APIRouter()
log = logging.getLogger("dmu.api")

# Год выпуска трека не меняется: если выяснили у Deezer, помним неделю в кэше,
# а в базу пишем навсегда.
TRACK_INFO_TTL = 7 * 24 * 3600


def _error(message: str) -> JSONResponse:
    return JSONResponse(
        {"status": "failed", "error": message},
        media_type="application/json; charset=utf-8",
    )


class WarmRequest(BaseModel):
    """Треки волны, которые клиент просит прогреть.

    Карточки те же, что у `/api/play`: сервер сам заводит их в каталог, поэтому
    клиенту не нужно ничего досылать отдельно.
    """

    tracks: list[TrackCard] = []


class ParseRequest(BaseModel):
    text: str


class ResolveRequest(BaseModel):
    text: str
    limit: int = 50


class CommitRequest(BaseModel):
    tracks: list[dict]


class YandexRequest(BaseModel):
    token: str
    include_playlists: bool = True
    # Сколько треков брать за вызов. Верхняя граница — YANDEX_LIMIT.
    limit: int = 60


def _wanted_from_dict(track: dict) -> TrackCard:
    return TrackCard(
        id=str(track.get("id")),
        title=track.get("title") or "",
        artist=track.get("artist"),
        artist_id=track.get("artist_id"),
        album=track.get("album"),
        album_id=track.get("album_id"),
        duration=track.get("duration"),
        explicit=bool(track.get("explicit")),
        cover=track.get("cover"),
        preview=track.get("preview"),
        source=track.get("source") or "deezer",
        year=track.get("year"),
    )


def _save_wanted(conn, item: TrackCard, user_id: str) -> str:
    """Кладём карточку в каталог и ставим лайк — так трек попадает в библиотеку.

    Скачивать файлы больше не нужно: сервер сам отдаёт звук по запросу
    (`/api/stream`, `/rest/stream`), поэтому побочных заданий здесь нет.
    """
    track_id = ensure_track(conn, item)
    return reactions.set_like(conn, user_id, track_id)


@router.get("/search")
async def search(request: Request, q: str = "", limit: int = 25) -> object:
    query = q.strip()
    if not query:
        raise SubsonicError(10, "Required parameter is missing: q")
    try:
        return await catalog.search(
            request.app.state.settings.db_path, query, max(1, min(limit, 50))
        )
    except catalog.CatalogError as exc:
        return _error(str(exc))


@router.get("/track/{track_id}/info")
async def track_info(
    request: Request, track_id: str, user: Principal = Depends(current_user)
) -> object:
    """Год выпуска трека для листа «О треке».

    Сначала смотрим базу (`tracks.year`, иначе `albums.year`). Если года нет, а id
    каталога — Deezer-число, один раз спрашиваем `/track/{id}` и запоминаем год:
    дальше он приходит в карточках поиска, волны и Главной. Недоступный Deezer
    не ошибка: отдаём `year: null`, лист просто не рисует строку.
    """
    db_path = request.app.state.settings.db_path
    with connect(db_path) as conn:
        canonical = resolve_track_id(conn, track_id)
        row = conn.execute(
            """
            SELECT COALESCE(t.year, al.year) AS year
              FROM tracks t
              LEFT JOIN albums al ON al.id = t.album_id
             WHERE t.id = ?
            """,
            (canonical,),
        ).fetchone()
    if row is None:
        return _error(f"Track not found: {track_id}")
    year = int(row["year"]) if row["year"] else None
    if year is None and canonical.startswith("tr_") and canonical[3:].isdigit():
        try:
            detail = await catalog.deezer(
                f"/track/{canonical[3:]}", {}, db_path, ttl=TRACK_INFO_TTL
            )
        except catalog.CatalogError:
            detail = None
        if isinstance(detail, dict):
            year = catalog.release_year(detail)
        if year:
            with connect(db_path) as conn:
                conn.execute(
                    "UPDATE tracks SET year = COALESCE(year, ?) WHERE id = ?",
                    (year, canonical),
                )
                conn.execute(
                    "UPDATE albums SET year = COALESCE(year, ?) "
                    "WHERE id = (SELECT album_id FROM tracks WHERE id = ?)",
                    (year, canonical),
                )
    return {"status": "ok", "track_id": canonical, "year": year}


@router.get("/wave")
async def my_wave(
    request: Request,
    limit: int = 20,
    exclude: str = "",
    seed_track: str = "",
    station: str = "",
    genre: str = "",
    subgenre: str = "",
    track_genres: bool = True,
    user: Principal = Depends(current_user),
) -> object:
    """«Моя волна»: треки из каталога по истории пользователя.

    Формат трека — тот же, что у `/api/search`: клиент разбирает каталог одним
    кодом. `seed` говорит, от чего волна оттолкнулась — это единственное, что
    пользователь может проверить глазами. `exclude` — id треков, которые уже
    стоят в очереди и не должны повториться в следующем куске; `seed_track`
    включает явный режим «Волна по треку», `station` — бесконечную станцию
    («work» — «Музыка для работы»).
    """
    limiter = getattr(request.app.state, "wave_limiter", None)
    if limiter is not None and not limiter.allow(user.user_id):
        raise SubsonicError(50, wave.LIMIT_MESSAGE)

    try:
        return await wave.wave_for_user(
            request.app.state.settings.db_path,
            user.user_id,
            max(1, min(limit, wave.MAX_LIMIT)),
            seed_track=seed_track or None,
            station=station or None,
            genre=genre or None,
            subgenre=subgenre or None,
            exclude_ids=wave.parse_exclude(exclude),
            track_genres=track_genres,
        )
    except wave.WaveTrackNotFound as exc:
        raise SubsonicError(70, str(exc)) from None
    except catalog.CatalogError as exc:
        return _error(str(exc))


@router.get("/home")
async def home_feed(
    request: Request,
    force: bool = False,
    user: Principal = Depends(current_user),
) -> object:
    """«Главная»: серверные полки (новинки, жанры, чарты).

    Кэш ответа — 6 часов в `catalog_cache`, `force=1` пересобирает. Ошибка
    каталога при пустом результате — честный `failed`, а не пустой экран.
    """
    try:
        return await home.home_shelves(
            request.app.state.settings.db_path, user.user_id, force=force
        )
    except catalog.CatalogError as exc:
        return _error(str(exc))


@router.post("/warm")
async def warm(
    request: Request,
    body: WarmRequest,
    background: BackgroundTasks,
    user: Principal = Depends(current_user),
) -> object:
    """Заранее ищет ссылки первых треков волны.

    Ответ уходит сразу, поиск идёт фоном: на 1 vCPU он держит единственное ядро,
    поэтому очередь короткая (`player.WARM_LIMIT`). Ошибки прогрева клиенту не
    нужны — те же ошибки он получит при клике, но уже с понятным сообщением.
    """
    cards = list(body.tracks or [])[: player.WARM_LIMIT]
    if cards:
        background.add_task(player.warm_tracks, request.app.state.settings, cards)
    return {"status": "ok", "queued": len(cards)}


@router.get("/artist/{artist_id}/picture")
async def artist_picture(request: Request, artist_id: str) -> object:
    """Фото для Волны без загрузки дискографии, топа и похожих артистов."""
    raw = artist_id.removeprefix("ar_")
    if not raw.isascii() or not raw.isdigit():
        return {"picture": None}
    try:
        artist = await catalog.deezer(
            f"/artist/{raw}", {}, request.app.state.settings.db_path, ttl=catalog.ARTIST_PAGE_TTL
        )
    except catalog.CatalogError:
        return {"picture": None}
    return {"picture": artist.get("picture_big") or catalog.artist_item(artist)["picture"]}


@router.get("/artist/{artist_id}")
async def artist(request: Request, artist_id: str) -> object:
    """Экран артиста: вся дискография Deezer, топ, похожие."""
    try:
        return await catalog.artist_page(
            request.app.state.settings.db_path, artist_id
        )
    except catalog.CatalogError as exc:
        return _error(str(exc))


@router.get("/album/{album_id}")
async def album(request: Request, album_id: str) -> object:
    try:
        return await catalog.album_with_tracks(
            request.app.state.settings.db_path, album_id
        )
    except catalog.CatalogError as exc:
        return _error(str(exc))


class ArtistPrefRequest(BaseModel):
    """«Чаще этого артиста» / «не играть этого артиста» из меню трека."""

    artist_id: str
    mode: Literal["more", "mute"]


@router.post("/artist-pref")
def set_artist_pref(
    request: Request, body: ArtistPrefRequest, user: Principal = Depends(current_user)
) -> object:
    try:
        with connect(request.app.state.settings.db_path) as conn:
            artist_id = artist_prefs.set_pref(conn, user.user_id, body.artist_id, body.mode)
    except ValueError as exc:
        raise SubsonicError(10, str(exc)) from None
    return {"status": "ok", "artist_id": artist_id, "mode": body.mode}


@router.delete("/artist-pref/{artist_id}")
def clear_artist_pref(
    request: Request, artist_id: str, user: Principal = Depends(current_user)
) -> object:
    with connect(request.app.state.settings.db_path) as conn:
        removed = artist_prefs.clear_pref(conn, user.user_id, artist_id)
    return {"status": "ok", "removed": removed}


@router.post("/import/parse")
def import_parse(body: ParseRequest) -> object:
    lines = importer.parse_text(body.text)
    return {
        "lines": [line.as_dict() for line in lines],
        "total": len(lines),
        "skipped": len([1 for _ in body.text.splitlines() if _]) - len(lines),
    }


@router.post("/import/resolve")
async def import_resolve(request: Request, body: ResolveRequest) -> object:
    lines = importer.parse_text(body.text)
    if not lines:
        raise SubsonicError(10, "Не нашлось ни одной строки вида «Артист - Название»")

    parsed = importer.parse_text(body.text)[: max(1, min(body.limit, 200))]
    results = await importer.resolve(request.app.state.settings.db_path, parsed)
    matched = [item for item in results if item["matched"]]
    # `status` обязателен: клиент (DMU 0.1.24) считает ответ без него отказом
    # сервера и не доходит до `commit`.
    return {
        "status": "ok",
        "results": results,
        "total": len(results),
        "matched": len(matched),
        "not_found": len(results) - len(matched),
    }


@router.post("/import/commit")
def import_commit(
    request: Request, body: CommitRequest, user: Principal = Depends(current_user)
) -> object:
    if not body.tracks:
        raise SubsonicError(10, "Пустой список треков")

    with connect(request.app.state.settings.db_path) as conn:
        summary = importer.commit(
            conn,
            body.tracks,
            lambda c, track: _save_wanted(c, _wanted_from_dict(track), user.user_id),
        )

    # `queued` остаётся в ответе для старых клиентов: скачиваний в очередь
    # больше нет, треки сразу доступны через серверный источник.
    return {"status": "ok", "added": summary["added"], "skipped": summary["skipped"], "queued": 0}


# Сколько треков забираем из Яндекса за один вызов импорта. Столько же, сколько
# у ручного пути: 60 строк — это уже 60 заданий в очереди.
YANDEX_LIMIT = 60


@router.post("/import/yandex")
async def import_yandex(body: YandexRequest) -> object:
    token = body.token.strip()
    if not token:
        raise SubsonicError(10, "Нужен токен Яндекс Музыки")
    try:
        lines = await yandex.export_lines(token, body.include_playlists)
    except yandex.YandexError as exc:
        return _error(str(exc))

    return {"status": "ok", "total": len(lines), "text": "\n".join(lines)}


@router.post("/import/yandex/all")
async def import_yandex_all(
    request: Request, body: YandexRequest, user: Principal = Depends(current_user)
) -> object:
    """Яндекс одним действием: забрать, подобрать в каталоге и добавить в библиотеку.

    Ручной путь — три запроса (`yandex` → `resolve` → `commit`); здесь те же шаги
    вызваны подряд тем же кодом, поэтому результат совпадает с ним. Отчёт говорит
    сразу, сколько строк забрали, сколько нашлось и сколько встало в очередь.
    """
    token = body.token.strip()
    if not token:
        raise SubsonicError(10, "Нужен токен Яндекс Музыки")

    limit = max(1, min(body.limit, YANDEX_LIMIT))
    try:
        raw = await yandex.export_lines(token, body.include_playlists, limit)
    except yandex.YandexError as exc:
        return _error(str(exc))

    parsed = importer.parse_text("\n".join(raw))[:limit]
    if not parsed:
        raise SubsonicError(10, "Яндекс ничего не вернул: лайки и плейлисты пусты")

    results = await importer.resolve(request.app.state.settings.db_path, parsed)
    tracks = [item["track"] for item in results if item["matched"]]

    with connect(request.app.state.settings.db_path) as conn:
        summary = importer.commit(
            conn,
            tracks,
            lambda c, track: _save_wanted(c, _wanted_from_dict(track), user.user_id),
        )

    return {
        "status": "ok",
        "lines": len(parsed),
        "resolved": len(tracks),
        "added": summary["added"],
        "queued": 0,
        "missed": len(parsed) - len(tracks),
    }


@router.get("/likes")
def likes(request: Request, user: Principal = Depends(current_user)) -> object:
    with connect(request.app.state.settings.db_path) as conn:
        rows = conn.execute(
            """
            SELECT t.id, t.title, t.duration, t.is_uncensored,
                   ar.name AS artist, t.artist_id,
                   al.name AS album, t.album_id, al.cover_art,
                   (SELECT s.ref FROM sources s
                     WHERE s.track_id = t.id AND s.provider = 'deezer'
                     ORDER BY s.id DESC LIMIT 1) AS preview
            FROM likes l
            JOIN tracks t ON t.id = l.track_id
            LEFT JOIN artists ar ON ar.id = t.artist_id
            LEFT JOIN albums al ON al.id = t.album_id
            WHERE l.user_id = ?
            ORDER BY l.created_at DESC
            """,
            (user.user_id,),
        ).fetchall()

    return {
        "tracks": [
            {
                "id": row["id"],
                "title": row["title"],
                "artist": row["artist"],
                "artist_id": row["artist_id"],
                "album": row["album"],
                "album_id": row["album_id"],
                "duration": row["duration"],
                "explicit": bool(row["is_uncensored"]),
                "cover": row["cover_art"],
                "preview": row["preview"],
                "state": "queued",
                "source": "library",
            }
            for row in rows
        ]
    }
