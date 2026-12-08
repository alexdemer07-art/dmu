"""Списки и поиск. Пока по локальной БД; позже сюда приедет каталог Deezer."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request

from .. import catalog, models
from ..db import connect
from ..subsonic import current_user, ok
from ..tracks import TrackCard, ensure_album, ensure_artist, ensure_track
from ..users import Principal

router = APIRouter()

_TRACK_SELECT = """
    SELECT t.*, al.name AS album_name, ar.name AS artist_name
    FROM tracks t
    LEFT JOIN albums al ON al.id = t.album_id
    LEFT JOIN artists ar ON ar.id = t.artist_id
"""


def _liked(conn: sqlite3.Connection, user_id: str) -> set[str]:
    """Лайки конкретного пользователя. Без user_id следующий этап изолирует не всё."""
    return {
        row["track_id"]
        for row in conn.execute("SELECT track_id FROM likes WHERE user_id = ?", (user_id,))
    }


def _songs(rows, liked: set[str]) -> list[dict]:
    return [models.child(row, row["id"] in liked) for row in rows]


@router.get("/getStarred2.view")
@router.get("/getStarred2")
def get_starred2(request: Request, user: Principal = Depends(current_user)) -> object:
    with connect(request.app.state.settings.db_path) as conn:
        rows = conn.execute(
            _TRACK_SELECT
            + " JOIN likes l ON l.track_id = t.id AND l.user_id = ? "
            + "ORDER BY l.created_at DESC",
            (user.user_id,),
        ).fetchall()
        liked = _liked(conn, user.user_id)

    return ok({"starred2": {"song": _songs(rows, liked)}})


@router.get("/getAlbumList2.view")
@router.get("/getAlbumList2")
def get_album_list2(
    request: Request,
    type: str = "newest",
    size: int = 50,
    offset: int = 0,
) -> object:
    order = {
        "newest": "al.created_at DESC",
        "alphabeticalByName": "al.name COLLATE NOCASE",
        "alphabeticalByArtist": "ar.name COLLATE NOCASE",
        "recent": "al.created_at DESC",
        "random": "RANDOM()",
    }.get(type, "al.created_at DESC")

    with connect(request.app.state.settings.db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT al.id, al.name, al.year, al.artist_id, al.cover_art, al.created_at,
                   ar.name AS artist_name,
                   COUNT(t.id) AS song_count,
                   COALESCE(SUM(t.duration), 0) AS total_duration
            FROM albums al
            LEFT JOIN artists ar ON ar.id = al.artist_id
            LEFT JOIN tracks t ON t.album_id = al.id
            GROUP BY al.id
            ORDER BY {order}
            LIMIT ? OFFSET ?
            """,
            (max(1, min(size, 500)), max(0, offset)),
        ).fetchall()

    albums = [
        {
            "id": row["id"],
            "name": row["name"],
            "artist": row["artist_name"],
            "artistId": row["artist_id"],
            "coverArt": row["id"],
            "songCount": row["song_count"],
            "duration": row["total_duration"],
            "created": row["created_at"],
            "year": row["year"],
        }
        for row in rows
    ]

    return ok({"albumList2": {"album": albums}})


@router.get("/getRandomSongs.view")
@router.get("/getRandomSongs")
def get_random_songs(request: Request, size: int = 20, user: Principal = Depends(current_user)) -> object:
    with connect(request.app.state.settings.db_path) as conn:
        rows = conn.execute(
            _TRACK_SELECT + " ORDER BY RANDOM() LIMIT ?",
            (max(1, min(size, 500)),),
        ).fetchall()
        liked = _liked(conn, user.user_id)

    return ok({"randomSongs": {"song": _songs(rows, liked)}})


@router.get("/search3.view")
@router.get("/search3")
async def search3(
    request: Request,
    query: str = "",
    songCount: int = 20,
    songOffset: int = 0,
    albumCount: int = 20,
    artistCount: int = 20,
    user: Principal = Depends(current_user),
) -> object:
    """Поиск треков: живой каталог Deezer, а не только уже проиндексированное.

    Раньше искали `LIKE` по таблице `tracks` — там лежит только то, что человек
    уже слушал, и на новом аккаунте это пусто. Теперь треки берутся из Deezer и
    заводятся в каталог через `ensure_track`, поэтому их сразу можно играть и
    скачивать: `song.id` = `tr_<deezer_id>`, тот же, что ждёт `/rest/stream`.

    Пустой запрос — это не «ничего»: так все Subsonic-клиенты просят экран
    «Треки», то есть всю библиотеку. Раньше здесь оставался пустой список, и
    вкладка «Треки» была пустой даже при пятистах треках в каталоге.
    Пагинация — `songCount`/`songOffset`, порядок устойчивый (новые сверху,
    затем id), иначе вторая страница повторяла бы первую.

    Deezer недоступен — честно отдаём то, что уже есть в локальном каталоге.
    """
    settings = request.app.state.settings
    q = (query or "").strip()
    # Пустая выборка — это «вся библиотека», ей нужны страницы по 200; поиск
    # у Deezer живёт в пределах полусотни, больше не просим.
    limit = max(1, min(songCount or 20, 500 if not q else 50))
    offset = max(0, songOffset or 0)

    songs: list[dict] = []
    albums: list[dict] = []
    artists: list[dict] = []

    if not q:
        with connect(settings.db_path) as conn:
            rows = conn.execute(
                _TRACK_SELECT
                + " ORDER BY t.created_at DESC, t.id LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
            liked = _liked(conn, user.user_id)
        songs = _songs(rows, liked)
    elif q:
        try:
            found = await catalog.search(settings.db_path, q, limit=limit)
        except catalog.CatalogError:
            found = None

        if found is not None:
            with connect(settings.db_path) as conn:
                ids: list[str] = []
                for item in (found.get("tracks") or [])[:limit]:
                    card = TrackCard(
                        id=str(item.get("id")),
                        title=item.get("title") or "",
                        artist=item.get("artist"),
                        artist_id=item.get("artist_id"),
                        album=item.get("album"),
                        album_id=item.get("album_id"),
                        duration=item.get("duration"),
                        explicit=bool(item.get("explicit")),
                        cover=item.get("cover"),
                        preview=item.get("preview"),
                        source=item.get("source") or "deezer",
                        track_no=item.get("track_no"),
                        disc_no=item.get("disc_no"),
                    )
                    ids.append(ensure_track(conn, card))
                if ids:
                    marks = ",".join("?" for _ in ids)
                    rows = conn.execute(
                        _TRACK_SELECT + f" WHERE t.id IN ({marks})", ids
                    ).fetchall()
                    liked = _liked(conn, user.user_id)
                    by_id = {row["id"]: row for row in rows}
                    # Порядок Deezer сохраняем: релевантность важнее id.
                    songs = [models.child(by_id[i], i in liked) for i in ids if i in by_id]
                # Артисты и альбомы из поиска: заводим в каталог (иначе
                # getArtist/getAlbum по этим id не найдут строку) и отдаём в
                # Subsonic-форме, чтобы карточки в выдаче были кликабельны.
                for item in (found.get("albums") or [])[: max(1, albumCount)]:
                    aid = ensure_artist(conn, str(item.get("artist_id") or ""), item.get("artist") or "")
                    alid = ensure_album(
                        conn, str(item.get("id") or ""), aid, item.get("title") or "", item.get("cover")
                    )
                    albums.append({
                        "id": alid,
                        "name": item.get("title"),
                        "artist": item.get("artist"),
                        "artistId": aid,
                        "coverArt": alid,
                        "songCount": item.get("tracks") or 0,
                        "duration": None,
                        "created": None,
                        "year": item.get("year"),
                    })
                for item in (found.get("artists") or [])[: max(1, artistCount)]:
                    aid = ensure_artist(conn, str(item.get("id") or ""), item.get("name") or "")
                    artists.append({
                        "id": aid,
                        "name": item.get("name"),
                        "artistImageUrl": item.get("picture"),
                        "albumCount": item.get("albums") or 0,
                        "coverArt": None,
                    })
        else:
            pattern = f"%{q}%"
            with connect(settings.db_path) as conn:
                rows = conn.execute(
                    _TRACK_SELECT + " WHERE t.title LIKE ? OR ar.name LIKE ? LIMIT ?",
                    (pattern, pattern, limit),
                ).fetchall()
                liked = _liked(conn, user.user_id)
            songs = _songs(rows, liked)

    return ok({"searchResult3": {"song": songs, "album": albums, "artist": artists}})
