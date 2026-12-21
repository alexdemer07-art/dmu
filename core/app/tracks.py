"""Карточка трека из каталога → строки в `artists`, `albums`, `tracks`, `sources`.

Карточка приходит от каталога (Deezer/Last.fm) и нужна двум разным действиям:
«лайкнуть» (`/api/want`, ставит лайк и задание воркеру) и «играть» (`/api/play`,
не ставит ни того, ни другого). Сам каталог в обоих случаях одинаковый, поэтому
он вынесен сюда: расхождение в id между лайком и воспроизведением означало бы
два разных трека на одну песню.
"""

from __future__ import annotations

import sqlite3
import threading

from pydantic import BaseModel, Field

from . import matching

# Резолв «поиск существующего + вставка нового» — под процессным lock'ом:
# два параллельных запроса с разными Deezer-id одной песни иначе оба не найдут
# строку и заведут два трека. Транзакция SQLite сериализует только запись.
_RESOLVE_LOCK = threading.RLock()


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
    # Год выпуска, если карточка его знает (новинки с датой релиза, открытый
    # альбом). В выдаче поиска Deezer даты нет — тогда пусто, догрузится лениво.
    year: int | None = None


def prefixed(prefix: str, raw: str) -> str:
    """`tr` + id каталога → id в нашей базе. Пусто — предсказуемая заглушка."""
    return f"{prefix}_{raw}" if raw else f"{prefix}_unknown"


def track_id(card: TrackCard) -> str:
    return prefixed("tr", card.id)


def resolve_track_id(conn: sqlite3.Connection, track_id: str) -> str:
    """Старый id удалённого дубля → id канона; обычный/неизвестный не меняется."""
    current = track_id
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        row = conn.execute(
            "SELECT track_id FROM track_aliases WHERE alias_id = ?", (current,)
        ).fetchone()
        if row is None:
            return current
        current = row["track_id"]
    return current


def has_file(conn: sqlite3.Connection, track_id: str) -> bool:
    """Есть ли у трека уже скачанный файл (blob или заполненные поля файла)."""
    row = conn.execute(
        "SELECT size, suffix, content_type FROM tracks WHERE id = ?", (track_id,)
    ).fetchone()
    if row is not None and (row["size"] or row["suffix"] or row["content_type"]):
        return True
    return (
        conn.execute(
            "SELECT 1 FROM track_blobs WHERE track_id = ? LIMIT 1", (track_id,)
        ).fetchone()
        is not None
    )


def _store_key(
    conn: sqlite3.Connection, track: str, artist_key: str, title_key: str
) -> None:
    conn.execute(
        "INSERT INTO track_keys(track_id, artist_key, title_key) VALUES(?, ?, ?) "
        "ON CONFLICT(track_id) DO UPDATE SET artist_key = excluded.artist_key, "
        "title_key = excluded.title_key",
        (track, artist_key, title_key),
    )


def _track_links(conn: sqlite3.Connection, track_ids: list[str]) -> dict[str, int]:
    """Число связей с треком — тот же критерий канона, что и в миграции v12."""
    counts = {track_id: 0 for track_id in track_ids}
    if not counts:
        return counts
    marks = ",".join("?" for _ in track_ids)
    for table in (
        "likes",
        "dislikes",
        "plays",
        "listens",
        "playlist_items",
        "sources",
        "source_streams",
        "track_blobs",
        "track_sources",
        "track_genres",
    ):
        for row in conn.execute(
            f"SELECT track_id, COUNT(*) AS n FROM {table} "
            f"WHERE track_id IN ({marks}) GROUP BY track_id",
            track_ids,
        ):
            if row["track_id"] in counts:
                counts[row["track_id"]] += int(row["n"])
    for row in conn.execute(
        f"SELECT json_extract(payload, '$.track_id') AS track_id, COUNT(*) AS n "
        f"FROM jobs WHERE json_valid(payload) "
        f"AND json_extract(payload, '$.track_id') IN ({marks}) GROUP BY 1",
        track_ids,
    ):
        if row["track_id"] in counts:
            counts[row["track_id"]] += int(row["n"])
    return counts


def _find_canonical(
    conn: sqlite3.Connection, artist_key: str, title_key: str, duration: int | None
) -> str | None:
    """Совместимый существующий трек по ключу и окну длительности, если есть."""
    rows = conn.execute(
        "SELECT t.id, t.duration, t.created_at, t.size, t.suffix, t.content_type, "
        "(SELECT COUNT(*) FROM track_blobs tb WHERE tb.track_id = t.id) AS blobs "
        "FROM track_keys k JOIN tracks t ON t.id = k.track_id "
        "WHERE k.artist_key = ? AND k.title_key = ?",
        (artist_key, title_key),
    ).fetchall()
    compatible = [
        row for row in rows if matching.duration_match(row["duration"], duration)
    ]
    if not compatible:
        return None
    links = _track_links(conn, [row["id"] for row in compatible])
    metas = [
        {
            "track_id": row["id"],
            "links": links.get(row["id"], 0),
            "has_file": bool(
                row["blobs"] or row["size"] or row["suffix"] or row["content_type"]
            ),
            "created_at": row["created_at"],
        }
        for row in compatible
    ]
    picked = matching.pick_canonical(metas)
    return str(picked["track_id"]) if picked is not None else None


def ensure_track(conn: sqlite3.Connection, card: TrackCard) -> str:
    """Кладёт артиста, альбом, трек и превью в каталог. Возвращает id канона.

    Если карточка из другого издания уже есть в каталоге (другой Deezer-id,
    та же песня в окне длительности), новая строка не создаётся: возвращается
    id существующего канона. Лайк и задание воркеру здесь не появляются: это
    отдельные действия со своими правилами (`/api/want`). Иначе обычное
    прослушивание ставило бы лайк и отправляло ПК качать файл, которого
    человек не просил.
    """
    track = track_id(card)
    artist_key, title_key = matching.track_key(card.artist, card.title)
    with _RESOLVE_LOCK:
        canonical = resolve_track_id(conn, track)
        if canonical != track:
            # Старый id удалённого дубля: его работа — вести на канон.
            return canonical

        existing = conn.execute("SELECT 1 FROM tracks WHERE id = ?", (track,)).fetchone()
        if existing is None and artist_key and title_key:
            found = _find_canonical(conn, artist_key, title_key, card.duration)
            if found is not None:
                return found

        artist_id = prefixed(
            "ar", card.artist_id or (card.artist or "").lower().replace(" ", "_")
        )
        album_id = prefixed("al", card.album_id or (card.album or "").lower().replace(" ", "_"))

        conn.execute(
            "INSERT INTO artists(id, name) VALUES(?, ?) ON CONFLICT(id) DO UPDATE SET name = excluded.name",
            (artist_id, card.artist or "Unknown artist"),
        )
        conn.execute(
            "INSERT INTO albums(id, artist_id, name, cover_art, year) VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name, "
            "cover_art = COALESCE(excluded.cover_art, albums.cover_art), "
            "year = COALESCE(albums.year, excluded.year)",
            (album_id, artist_id, card.album or "Unknown album", card.cover, card.year),
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title, track_no, disc_no, duration, year, is_uncensored) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET title = excluded.title, "
            "track_no = COALESCE(excluded.track_no, tracks.track_no), "
            "disc_no = COALESCE(excluded.disc_no, tracks.disc_no), "
            "duration = COALESCE(excluded.duration, tracks.duration), "
            "year = COALESCE(tracks.year, excluded.year)",
            (
                track,
                album_id,
                artist_id,
                card.title,
                card.track_no,
                card.disc_no,
                card.duration,
                card.year,
                1 if card.explicit else 0,
            ),
        )
        _store_key(conn, track, artist_key, title_key)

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
    "has_file",
    "prefixed",
    "resolve_track_id",
    "track_id",
]
