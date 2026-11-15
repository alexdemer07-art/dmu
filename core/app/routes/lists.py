"""Списки и поиск. Пока по локальной БД; позже сюда приедет каталог Deezer."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request

from .. import models
from ..db import connect
from ..subsonic import current_user, ok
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
def search3(
    request: Request,
    query: str = "",
    songCount: int = 20,
    albumCount: int = 20,
    artistCount: int = 20,
    user: Principal = Depends(current_user),
) -> object:
    pattern = f"%{query.strip()}%"
    with connect(request.app.state.settings.db_path) as conn:
        songs = conn.execute(
            _TRACK_SELECT + " WHERE t.title LIKE ? OR ar.name LIKE ? LIMIT ?",
            (pattern, pattern, max(0, songCount)),
        ).fetchall()
        albums = conn.execute(
            "SELECT id, name, artist_id, year, cover_art, created_at FROM albums "
            "WHERE name LIKE ? LIMIT ?",
            (pattern, max(0, albumCount)),
        ).fetchall()
        artists = conn.execute(
            "SELECT id, name, cover_art, created_at FROM artists WHERE name LIKE ? LIMIT ?",
            (pattern, max(0, artistCount)),
        ).fetchall()
        liked = _liked(conn, user.user_id)

    return ok(
        {
            "searchResult3": {
                "song": _songs(songs, liked),
                "album": [
                    {
                        "id": row["id"],
                        "name": row["name"],
                        "artistId": row["artist_id"],
                        "coverArt": row["id"],
                        "year": row["year"],
                        "created": row["created_at"],
                    }
                    for row in albums
                ],
                "artist": [
                    {
                        "id": row["id"],
                        "name": row["name"],
                        "coverArt": row["cover_art"] or row["id"],
                    }
                    for row in artists
                ],
            }
        }
    )
