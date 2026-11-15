"""Навигация: музыкальные папки, исполнители, альбомы, треки, жанры."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request

from .. import catalog, models, wave
from ..db import connect
from ..subsonic import SubsonicError, current_user, ok
from ..users import Principal

router = APIRouter()


def _db(request: Request) -> sqlite3.Connection:
    return connect(request.app.state.settings.db_path)


def _liked_ids(conn: sqlite3.Connection, user_id: str) -> set[str]:
    """Лайкнутое конкретным пользователем: звёздочка в ответе — его, не общая."""
    return {
        row["track_id"]
        for row in conn.execute("SELECT track_id FROM likes WHERE user_id = ?", (user_id,))
    }


@router.get("/getMusicFolders.view")
@router.get("/getMusicFolders")
def get_music_folders() -> object:
    return ok({"musicFolders": {"musicFolder": [{"id": "1", "name": "Music"}]}})


@router.get("/getArtists.view")
@router.get("/getArtists")
def get_artists(request: Request) -> object:
    with _db(request) as conn:
        rows = conn.execute(
            """
            SELECT a.id, a.name, a.cover_art, COUNT(al.id) AS album_count
            FROM artists a
            LEFT JOIN albums al ON al.artist_id = a.id
            GROUP BY a.id
            ORDER BY a.name COLLATE NOCASE
            """
        ).fetchall()

    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(models.index_letter(row["name"]), []).append(
            {
                "id": row["id"],
                "name": row["name"],
                "coverArt": row["cover_art"] or row["id"],
                "albumCount": row["album_count"],
            }
        )

    return ok(
        {
            "artists": {
                "ignoredArticles": "The El La Los Las Le Les",
                "index": [
                    {"name": letter, "artist": groups[letter]} for letter in sorted(groups)
                ],
            }
        }
    )


@router.get("/getArtist.view")
@router.get("/getArtist")
def get_artist(request: Request, id: str) -> object:
    with _db(request) as conn:
        artist_row = conn.execute(
            "SELECT id, name, cover_art, created_at FROM artists WHERE id = ?", (id,)
        ).fetchone()
        if artist_row is None:
            raise SubsonicError(70, f"Artist not found: {id}")

        album_rows = conn.execute(
            """
            SELECT al.id, al.name, al.year, al.artist_id, al.created_at,
                   ar.name AS artist_name,
                   COUNT(t.id) AS song_count,
                   COALESCE(SUM(t.duration), 0) AS total_duration
            FROM albums al
            LEFT JOIN artists ar ON ar.id = al.artist_id
            LEFT JOIN tracks t ON t.album_id = al.id
            WHERE al.artist_id = ?
            GROUP BY al.id
            ORDER BY al.year, al.name COLLATE NOCASE
            """,
            (id,),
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
        for row in album_rows
    ]

    return ok({"artist": models.artist(artist_row, albums)})


@router.get("/getAlbum.view")
@router.get("/getAlbum")
def get_album(
    request: Request, id: str, user: Principal = Depends(current_user)
) -> object:
    with _db(request) as conn:
        album_row = conn.execute(
            """
            SELECT al.id, al.name, al.year, al.artist_id, al.cover_art, al.created_at,
                   ar.name AS artist_name
            FROM albums al
            LEFT JOIN artists ar ON ar.id = al.artist_id
            WHERE al.id = ?
            """,
            (id,),
        ).fetchone()
        if album_row is None:
            raise SubsonicError(70, f"Album not found: {id}")

        track_rows = conn.execute(
            """
            SELECT t.*, al.name AS album_name, ar.name AS artist_name
            FROM tracks t
            LEFT JOIN albums al ON al.id = t.album_id
            LEFT JOIN artists ar ON ar.id = t.artist_id
            WHERE t.album_id = ?
            ORDER BY t.disc_no, t.track_no, t.title COLLATE NOCASE
            """,
            (id,),
        ).fetchall()
        liked = _liked_ids(conn, user.user_id)

    songs = [models.child(row, row["id"] in liked) for row in track_rows]
    return ok({"album": models.album(album_row, songs)})


@router.get("/getSong.view")
@router.get("/getSong")
def get_song(request: Request, id: str, user: Principal = Depends(current_user)) -> object:
    with _db(request) as conn:
        row = conn.execute(
            """
            SELECT t.*, al.name AS album_name, ar.name AS artist_name
            FROM tracks t
            LEFT JOIN albums al ON al.id = t.album_id
            LEFT JOIN artists ar ON ar.id = t.artist_id
            WHERE t.id = ?
            """,
            (id,),
        ).fetchone()
        if row is None:
            raise SubsonicError(70, f"Song not found: {id}")
        liked = row["id"] in _liked_ids(conn, user.user_id)

    return ok({"song": models.child(row, liked)})


@router.get("/getGenres.view")
@router.get("/getGenres")
def get_genres() -> object:
    # Жанры появятся вместе с тегами; пустой список клиент переживает.
    return ok({"genres": {"genre": []}})


@router.get("/getSimilarSongs2.view")
@router.get("/getSimilarSongs2")
async def get_similar_songs2(
    request: Request,
    id: str = "",
    count: int = 20,
    user: Principal = Depends(current_user),
) -> object:
    """Похожие треки — это наша «Моя волна» в формате списка песен.

    Tempus спрашивает метод с карточки артиста, поэтому `id` уходит в волну
    якорем: если это наш артист каталога (`ar_<deezer id>`), семя берём из него,
    а историю пользователя добавляем рядом. Ошибка каталога остаётся ошибкой
    Subsonic (HTTP 200 + `failed`), а не пустым списком: «Deezer недоступен» и
    «похожего нет» — разные вещи.
    """
    limiter = getattr(request.app.state, "wave_limiter", None)
    if limiter is not None and not limiter.allow(user.user_id):
        raise SubsonicError(50, wave.LIMIT_MESSAGE)

    try:
        result = await wave.wave_for_user(
            request.app.state.settings.db_path,
            user.user_id,
            max(1, min(count, wave.MAX_LIMIT)),
            seed_artist=id,
        )
    except catalog.CatalogError as exc:
        raise SubsonicError(0, str(exc)) from None

    return ok({"similarSongs2": {"song": [wave.to_song(track) for track in result["tracks"]]}})

