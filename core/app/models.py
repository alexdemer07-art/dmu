"""Сборка ответов Subsonic из строк SQLite.

Поля выбраны по модели Child/AlbumID3/ArtistID3 в Tempus: без них клиент показывает пустоту
или падает на разборе.
"""

from __future__ import annotations

import sqlite3
from typing import Iterable

SUFFIX_TYPES = {
    "mp3": "audio/mpeg",
    "flac": "audio/flac",
    "m4a": "audio/mp4",
    "aac": "audio/aac",
    "ogg": "audio/ogg",
    "opus": "audio/opus",
    "wav": "audio/wav",
}


def content_type_for(suffix: str | None) -> str:
    return SUFFIX_TYPES.get((suffix or "mp3").lower(), "application/octet-stream")


def child(row: sqlite3.Row, liked: bool) -> dict:
    suffix = row["suffix"] or "mp3"
    year = row["year"]
    if year is None and "album_year" in row.keys():
        year = row["album_year"]
    return {
        "id": row["id"],
        "parent": row["album_id"],
        "isDir": False,
        "title": row["title"],
        "album": row["album_name"] if "album_name" in row.keys() else None,
        "artist": row["artist_name"] if "artist_name" in row.keys() else None,
        "track": row["track_no"],
        "year": year,
        "duration": row["duration"],
        "size": row["size"],
        "suffix": suffix,
        "contentType": row["content_type"] or content_type_for(suffix),
        "bitRate": row["bitrate"],
        # Поля `path` здесь нет и не будет: путь с ПК на сервере ничего не значит
        # и светит структуру чужой файловой системы (decisions.md:29).
        "coverArt": (row["album_id"] or row["id"]),
        "albumId": row["album_id"],
        "artistId": row["artist_id"],
        "type": "music",
        "isVideo": False,
        "starred": "1970-01-01T00:00:00Z" if liked else None,
    }


def album(row: sqlite3.Row, songs: Iterable[dict] | None = None) -> dict:
    songs = list(songs or [])
    total = sum(s.get("duration") or 0 for s in songs)
    return {
        "id": row["id"],
        "name": row["name"],
        "artist": row["artist_name"] if "artist_name" in row.keys() else None,
        "artistId": row["artist_id"],
        "coverArt": row["id"],
        "songCount": len(songs),
        "duration": total,
        "created": row["created_at"],
        "year": row["year"],
        "song": songs or None,
    }


def artist(row: sqlite3.Row, albums: Iterable[dict] | None = None) -> dict:
    albums = list(albums or [])
    return {
        "id": row["id"],
        "name": row["name"],
        # Обложки у артиста может не быть вовсе: у каталога её нет, а выдуманный
        # id (вроде `ar_...`) клиент отправит в getCoverArt и получит 70. Пусть
        # лучше не будет поля, чем мёртвая ссылка.
        "coverArt": row["cover_art"],
        "albumCount": len(albums),
        "album": albums or None,
    }


def index_letter(name: str) -> str:
    """Группировка для getArtists. Артикли отрезаем, как делают все серверы."""
    lowered = name.strip().lower()
    for article in ("the ", "a ", "an "):
        if lowered.startswith(article):
            name = name.strip()[len(article):]
            break
    stripped = name.strip()
    return stripped[0].upper() if stripped else "#"
