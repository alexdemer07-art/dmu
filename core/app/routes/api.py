"""Наш собственный API поверх Subsonic: каталог, лайки и задания для ПК.

Авторизация та же, что у Subsonic: `u` + (`p` | `t`+`s`) в query string.
Всё личное — лайки, задания, история — пишется от имени того, кто пришёл.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import artist_prefs, catalog, home, importer, track_genres, wave, yandex
from ..db import connect
from ..sharing import visible_peer_condition
from ..subsonic import SubsonicError, current_user
from .. import reactions
from ..tracks import TrackCard, ensure_track, has_file, resolve_track_id
from ..users import Principal
from . import player

router = APIRouter()
log = logging.getLogger("dmu.api")

# Сколько раз пробуем задание, прежде чем сдаться. Источники нестабильны: один сбой
# не должен отправлять трек в вечный «failed».
MAX_JOB_ATTEMPTS = 3
# Аренда задания: не отчитался за это время — задание возвращается в очередь.
LEASE_SECONDS = 120
# Год выпуска трека не меняется: если выяснили у Deezer, помним неделю в кэше,
# а в базу пишем навсегда.
TRACK_INFO_TTL = 7 * 24 * 3600


def _error(message: str) -> JSONResponse:
    return JSONResponse(
        {"status": "failed", "error": message},
        media_type="application/json; charset=utf-8",
    )


class WantItem(TrackCard):
    """Карточка трека из каталога, которую пользователь хочет сохранить.

    Поля — общие с `/api/play` (`tracks.TrackCard`): каталог один, разница
    только в том, что здесь добавляются лайк и задание воркеру.
    """


class WarmRequest(BaseModel):
    """Треки волны, которые клиент просит прогреть.

    Карточки те же, что у `/api/play`: сервер сам заводит их в каталог, поэтому
    клиенту не нужно ничего досылать отдельно.
    """

    tracks: list[TrackCard] = []


class JobResult(BaseModel):
    """Отчёт ПК-воркера о выполненном задании."""

    state: Literal["done", "failed"]
    error: str | None = None
    provider: str | None = None
    ref: str | None = None
    # Устаревшее поле: путь с ПК на сервере ничего не значит (decisions.md:29).
    # Принимаем, чтобы старый воркер не падал, но в базу не пишем.
    path: str | None = None
    size: int | None = None
    suffix: str | None = None
    content_type: str | None = None
    bitrate: int | None = None
    duration: int | None = None
    sha256: str | None = None
    # Сырые метаданные YouTube, увиденные воркером при поиске/скачивании.
    # Валидируются и режутся в `finish_job`: чужой форме задание не ломаем.
    source_meta: Any = None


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


def _wanted_from_dict(track: dict) -> WantItem:
    return WantItem(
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


def _save_wanted(conn, item: WantItem, user_id: str) -> str:
    """Кладём карточку в библиотеку и ставим лайк. Файла пока нет — его принесёт воркер.

    Каталог общий с `/api/play` (`tracks.ensure_track`); здесь добавляются ровно
    два побочных действия «хочу сохранить»: лайк и задание на скачивание.
    """
    track_id = ensure_track(conn, item)
    track_id = reactions.set_like(conn, user_id, track_id)

    # Задание для ПК-воркера: найти файл без цензуры и положить в библиотеку.
    payload = {
        "track_id": track_id,
        "title": item.title,
        "artist": item.artist,
        "album": item.album,
        "duration": item.duration,
        "explicit": item.explicit,
    }
    # Дедупликация — в пределах очереди одного человека: у каждого свой ПК и свои
    # задания. Общая очередь означала бы, что лайк второго пользователя не создаёт
    # задания: «кто-то уже качает» — но качает он на своём компьютере. Готовый
    # файл у канона — тоже повод не ставить задание заново.
    pending = conn.execute(
        "SELECT 1 FROM jobs WHERE kind = 'download' AND state IN ('pending', 'running') "
        "AND user_id = ? AND json_extract(payload, '$.track_id') = ?",
        (user_id, track_id),
    ).fetchone()
    if pending is None and not has_file(conn, track_id):
        conn.execute(
            "INSERT INTO jobs(kind, payload, user_id) VALUES('download', ?, ?)",
            (json.dumps(payload, ensure_ascii=False), user_id),
        )

    return track_id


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


@router.get("/track/{track_id}/availability")
def availability(
    request: Request, track_id: str, user: Principal = Depends(current_user)
) -> object:
    """Откуда клиенту брать трек прямо сейчас.

    Порядок, который зафиксирован архитектурой: пиры → сервер → интернет.
    Здесь только ответ на вопрос «кто может отдать», без самого аудио.
    Состояние задания — своё: очередь у каждого пользователя своя.

    Пиры считаются только видимые: свой узел всегда, чужой — по `share_scope`.
    Файл, который держит чужой `private`-узел, для этого пользователя просто
    «не раздаётся» — иначе `peer_ids` стал бы списком чужих библиотек.
    """
    settings = request.app.state.settings
    since = (datetime.now(timezone.utc) - timedelta(seconds=settings.peer_ttl_seconds)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    visible, visible_params = visible_peer_condition(user.user_id)

    with connect(settings.db_path) as conn:
        track_id = resolve_track_id(conn, track_id)
        track = conn.execute("SELECT id FROM tracks WHERE id = ?", (track_id,)).fetchone()
        if track is None:
            raise SubsonicError(70, f"Song not found: {track_id}")

        # Файлов у трека бывает несколько (качества, версии). Берём тот, который
        # кто-то видимый реально держит, иначе — самый проверенный.
        blob = conn.execute(
            f"""
            SELECT b.hash, b.size, b.suffix, b.duration,
                   (SELECT COUNT(*) FROM peer_blobs pb
                      JOIN peers p ON p.id = pb.peer_id
                     WHERE pb.hash = b.hash
                       AND p.last_seen >= ?
                       AND (pb.last_seen IS NULL OR pb.last_seen >= ?)
                       AND p.endpoint IS NOT NULL
                       AND {visible}) AS visible_peers
              FROM track_blobs tb
              JOIN blobs b ON b.hash = tb.hash
             WHERE tb.track_id = ?
             ORDER BY (visible_peers > 0) DESC, tb.is_verified DESC
             LIMIT 1
            """,
            (since, since, *visible_params, track_id),
        ).fetchone()

        job = conn.execute(
            "SELECT state FROM jobs WHERE kind = 'download' AND user_id = ? "
            "AND json_extract(payload, '$.track_id') = ? ORDER BY id DESC LIMIT 1",
            (user.user_id, track_id),
        ).fetchone()

        peers = []
        if blob is not None:
            peers = conn.execute(
                f"SELECT p.id FROM peer_blobs pb JOIN peers p ON p.id = pb.peer_id "
                f"WHERE pb.hash = ? AND p.last_seen >= ? "
                f"AND (pb.last_seen IS NULL OR pb.last_seen >= ?) "
                f"AND p.endpoint IS NOT NULL AND {visible}",
                (blob["hash"], since, since, *visible_params),
            ).fetchall()

    if blob is None:
        return {
            "track_id": track_id,
            "available": False,
            "source": "internet",
            "peers": 0,
            "job": job["state"] if job else None,
        }

    return {
        "track_id": track_id,
        "available": True,
        "source": "peers" if peers else "library",
        "peers": len(peers),
        "peer_ids": [row["id"] for row in peers],
        "hash": blob["hash"],
        "size": blob["size"],
        "suffix": blob["suffix"],
        "duration": blob["duration"],
    }


@router.post("/want")
def want(request: Request, item: WantItem, user: Principal = Depends(current_user)) -> object:
    with connect(request.app.state.settings.db_path) as conn:
        track_id = _save_wanted(conn, item, user.user_id)
    return {"status": "ok", "track_id": track_id, "liked": True}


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
        queued = conn.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE state = 'pending' AND user_id = ?",
            (user.user_id,),
        ).fetchone()["n"]

    return {"status": "ok", "added": summary["added"], "skipped": summary["skipped"], "queued": queued}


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
        queued = conn.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE state = 'pending' AND user_id = ?",
            (user.user_id,),
        ).fetchone()["n"]

    return {
        "status": "ok",
        "lines": len(parsed),
        "resolved": len(tracks),
        "added": summary["added"],
        "queued": queued,
        "missed": len(parsed) - len(tracks),
    }


@router.delete("/want/{track_id}")
def unwant(request: Request, track_id: str, user: Principal = Depends(current_user)) -> object:
    with connect(request.app.state.settings.db_path) as conn:
        canonical = reactions.clear_like(conn, user.user_id, track_id)
    return {"status": "ok", "track_id": canonical, "liked": False}


@router.get("/jobs/next")
def next_job(request: Request, user: Principal = Depends(current_user)) -> object:
    """Воркер забирает одно задание.

    Аренда на LEASE_SECONDS: если воркер умер между «взял» и «отчитался», задание
    возвращается в очередь само, а не висит вечно. Выдача атомарная — одним UPDATE.
    Очередь личная: воркер видит только задания своего пользователя.
    """
    with connect(request.app.state.settings.db_path) as conn:
        row = conn.execute(
            """
            UPDATE jobs
               SET state = 'running',
                   attempts = attempts + 1,
                   lease_until = datetime('now', ?),
                   updated_at = datetime('now')
             WHERE id = (
                   SELECT id FROM jobs
                    WHERE user_id = ?
                      AND (state = 'pending'
                           OR (state = 'running'
                               AND (lease_until IS NULL OR lease_until < datetime('now'))))
                    ORDER BY id
                    LIMIT 1)
            RETURNING id, kind, payload, attempts
            """,
            (f"+{LEASE_SECONDS} seconds", user.user_id),
        ).fetchone()

    if row is None:
        return {"job": None}

    return {
        "job": {
            "id": row["id"],
            "kind": row["kind"],
            "attempts": row["attempts"],
            "payload": json.loads(row["payload"]),
        }
    }


@router.post("/jobs/{job_id}")
def finish_job(
    request: Request,
    job_id: int,
    result: JobResult,
    user: Principal = Depends(current_user),
) -> object:
    """Воркер отчитывается: файл скачан (путь, размер, формат) или задание провалено."""
    with connect(request.app.state.settings.db_path) as conn:
        job = conn.execute("SELECT id, user_id, payload FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if job is None:
            raise SubsonicError(70, f"Job not found: {job_id}")
        if job["user_id"] != user.user_id:
            # Чужое задание — не наше дело: и отчитаться за него нельзя.
            raise SubsonicError(50, "Job belongs to another user")

        payload = json.loads(job["payload"])
        track_id = payload.get("track_id")

        if result.state == "done" and track_id:
            # Абсолютный путь с ПК не сохраняем: сервер знает про файл только по blob.
            conn.execute(
                "UPDATE tracks SET size = ?, suffix = ?, content_type = ?, "
                "bitrate = ?, duration = COALESCE(?, duration) WHERE id = ?",
                (
                    result.size,
                    result.suffix,
                    result.content_type,
                    result.bitrate,
                    result.duration,
                    track_id,
                ),
            )
            if result.provider and result.ref:
                conn.execute(
                    "INSERT INTO sources(track_id, provider, ref, quality) VALUES(?, ?, ?, ?)",
                    (track_id, result.provider, result.ref, "full"),
                )
            if result.sha256:
                conn.execute(
                    "INSERT INTO blobs(hash, size, suffix, duration, bitrate) "
                    "VALUES(?, ?, ?, ?, ?) ON CONFLICT(hash) DO NOTHING",
                    (result.sha256, result.size, result.suffix, result.duration, result.bitrate),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO track_blobs(track_id, hash) VALUES(?, ?)",
                    (track_id, result.sha256),
                )

        conn.execute(
            "UPDATE jobs SET state = ?, updated_at = datetime('now') WHERE id = ?",
            (result.state, job_id),
        )

        # Провал — не приговор: возвращаем в очередь, пока попытки не кончились.
        attempts = conn.execute("SELECT attempts FROM jobs WHERE id = ?", (job_id,)).fetchone()[
            "attempts"
        ]
        next_state = result.state
        if result.state == "failed" and attempts < MAX_JOB_ATTEMPTS:
            next_state = "pending"
            conn.execute(
                "UPDATE jobs SET state = 'pending', updated_at = datetime('now') WHERE id = ?",
                (job_id,),
            )

    # Метаданные YouTube сохраняем после коммита основного отчёта: кривой
    # `source_meta` не должен откатывать файл и задание.
    if result.state == "done" and track_id and result.source_meta is not None:
        clean = track_genres.sanitize_source_meta(result.source_meta)
        provider = str(result.provider or "").strip().lower()
        if clean is not None and provider in ("", "yt-dlp", "youtube"):
            try:
                track_genres.save_evidence(
                    request.app.state.settings.db_path, track_id, "youtube", clean
                )
            except Exception as exc:  # noqa: BLE001 — метаданные не дороже скачанного трека
                log.warning("source_meta трека %s не сохранены: %s", track_id, type(exc).__name__)

    return {
        "status": "ok",
        "job_id": job_id,
        "state": next_state,
        "attempts": attempts,
        "will_retry": next_state == "pending",
    }


@router.get("/jobs")
def list_jobs(
    request: Request, limit: int = 20, user: Principal = Depends(current_user)
) -> object:
    with connect(request.app.state.settings.db_path) as conn:
        rows = conn.execute(
            "SELECT id, kind, state, attempts, payload, created_at, updated_at "
            "FROM jobs WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user.user_id, max(1, min(limit, 100))),
        ).fetchall()

    return {
        "jobs": [
            {
                "id": row["id"],
                "kind": row["kind"],
                "state": row["state"],
                "attempts": row["attempts"],
                "track_id": json.loads(row["payload"]).get("track_id"),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]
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
                     ORDER BY s.id DESC LIMIT 1) AS preview,
                   (SELECT j.state FROM jobs j
                     WHERE j.kind = 'download'
                       AND j.user_id = l.user_id
                       AND json_extract(j.payload, '$.track_id') = t.id
                     ORDER BY j.id DESC LIMIT 1) AS job_state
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
                "state": row["job_state"] or "queued",
                "source": "library",
            }
            for row in rows
        ]
    }
