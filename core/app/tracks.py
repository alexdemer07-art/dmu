"""Карточка трека из каталога → строки в `artists`, `albums`, `tracks`, `sources`.

Карточка приходит от каталога (Deezer/Last.fm) и нужна двум разным действиям:
«лайкнуть» (`/api/want`, ставит лайк и задание воркеру) и «играть» (`/api/play`,
не ставит ни того, ни другого). Сам каталог в обоих случаях одинаковый, поэтому
он вынесен сюда: расхождение в id между лайком и воспроизведением означало бы
два разных трека на одну песню.
"""

from __future__ import annotations

import sqlite3

from pydantic import BaseModel, Field


class TrackCard(BaseModel):
    """Карточка трека из каталога: то, что клиент уже показал на экране."""

    id: str
    title: str
    artist: str | None = None
    artist_id: str | None = None
    album: str | None = None
    album_id: str | None = None
    duration: int | None = None
    explicit: bool = False
    cover: str | None = None
    preview: str | None = None
    source: str = Field(default="deezer")
    # Позиция в альбоме. Нужна, чтобы экран альбома шёл по порядку, а не по
    # алфавиту: каталог отдаёт треки списком, и этот список — единственный
    # источник правильного номера (в `/album` отдельного поля нет).
    track_no: int | None = None
    disc_no: int | None = None


def prefixed(prefix: str, raw: str) -> str:
    """`tr` + id каталога → id в нашей базе. Пусто — предсказуемая заглушка."""
    return f"{prefix}_{raw}" if raw else f"{prefix}_unknown"


def track_id(card: TrackCard) -> str:
    return prefixed("tr", card.id)


def ensure_track(conn: sqlite3.Connection, card: TrackCard) -> str:
    """Кладёт артиста, альбом, трек и превью в каталог. Возвращает id трека.

    Лайк и задание воркеру здесь не появляются: это отдельные действия со своими
    правилами (`/api/want`). Иначе обычное прослушивание ставило бы лайк и
    отправляло ПК качать файл, которого человек не просил.
    """
    artist_id = prefixed(
        "ar", card.artist_id or (card.artist or "").lower().replace(" ", "_")
    )
    album_id = prefixed("al", card.album_id or (card.album or "").lower().replace(" ", "_"))
    track = track_id(card)

    conn.execute(
        "INSERT INTO artists(id, name) VALUES(?, ?) ON CONFLICT(id) DO UPDATE SET name = excluded.name",
        (artist_id, card.artist or "Unknown artist"),
    )
    conn.execute(
        "INSERT INTO albums(id, artist_id, name, cover_art) VALUES(?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET name = excluded.name, "
        "cover_art = COALESCE(excluded.cover_art, albums.cover_art)",
        (album_id, artist_id, card.album or "Unknown album", card.cover),
    )
    conn.execute(
        "INSERT INTO tracks(id, album_id, artist_id, title, track_no, disc_no, duration, is_uncensored) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET title = excluded.title, "
        "track_no = COALESCE(excluded.track_no, tracks.track_no), "
        "disc_no = COALESCE(excluded.disc_no, tracks.disc_no), "
        "duration = COALESCE(excluded.duration, tracks.duration)",
        (
            track,
            album_id,
            artist_id,
            card.title,
            card.track_no,
            card.disc_no,
            card.duration,
            1 if card.explicit else 0,
        ),
    )

    if card.preview:
        exists = conn.execute(
            "SELECT 1 FROM sources WHERE track_id = ? AND provider = ? AND ref = ?",
            (track, card.source, card.preview),
        ).fetchone()
        if exists is None:
            conn.execute(
                "INSERT INTO sources(track_id, provider, ref, quality) VALUES(?, ?, ?, ?)",
                (track, card.source, card.preview, "preview"),
            )

    return track


def ensure_artist(conn: sqlite3.Connection, raw_id: str, name: str) -> str:
    """Артист из каталога в БД (для результатов поиска). Возвращает `ar_...` id."""
    artist_id = prefixed("ar", raw_id)
    conn.execute(
        "INSERT INTO artists(id, name) VALUES(?, ?) ON CONFLICT(id) DO UPDATE SET name = excluded.name",
        (artist_id, name or "Unknown artist"),
    )
    return artist_id


def ensure_album(
    conn: sqlite3.Connection, raw_id: str, artist_id: str, name: str, cover: str | None
) -> str:
    """Альбом из каталога в БД (для результатов поиска). Возвращает `al_...` id."""
    album_id = prefixed("al", raw_id)
    conn.execute(
        "INSERT INTO albums(id, artist_id, name, cover_art) VALUES(?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET name = excluded.name, "
        "cover_art = COALESCE(excluded.cover_art, albums.cover_art)",
        (album_id, artist_id, name or "Unknown album", cover),
    )
    return album_id


__all__ = [
    "TrackCard",
    "ensure_track",
    "ensure_artist",
    "ensure_album",
    "prefixed",
    "track_id",
]
