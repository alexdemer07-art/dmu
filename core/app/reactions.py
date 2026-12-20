"""Тринарное отношение к треку: dislike | neutral | like.

Состояния взаимно исключающие: лайк снимает дизлайк, дизлайк снимает лайк,
`unstar`/`undislike` возвращают нейтральное (строки нет). Нейтральное состояние
не хранится. Все точки записи (`/api/want`, импорт, `/rest/star`, `/rest/dislike`)
идут сюда, чтобы одна песня не получила лайк и дизлайк одновременно, а старые
id удалённых дублей разворачивались в канон.
"""

from __future__ import annotations

import sqlite3

from .tracks import resolve_track_id


def set_like(conn: sqlite3.Connection, user_id: str, track_id: str) -> str:
    """Поставить лайк; существующий дизлайк снимается. Возвращает id канона."""
    canonical = resolve_track_id(conn, track_id)
    conn.execute(
        "INSERT INTO likes(user_id, track_id) VALUES(?, ?) "
        "ON CONFLICT(user_id, track_id) DO NOTHING",
        (user_id, canonical),
    )
    conn.execute(
        "DELETE FROM dislikes WHERE user_id = ? AND track_id = ?",
        (user_id, canonical),
    )
    return canonical


def clear_like(conn: sqlite3.Connection, user_id: str, track_id: str) -> str:
    """Снять лайк → нейтрально (если дизлайка не было). Возвращает id канона."""
    canonical = resolve_track_id(conn, track_id)
    conn.execute(
        "DELETE FROM likes WHERE user_id = ? AND track_id = ?",
        (user_id, canonical),
    )
    return canonical


def set_dislike(conn: sqlite3.Connection, user_id: str, track_id: str) -> str:
    """Поставить дизлайк; существующий лайк снимается. Возвращает id канона."""
    canonical = resolve_track_id(conn, track_id)
    conn.execute(
        "INSERT INTO dislikes(user_id, track_id) VALUES(?, ?) "
        "ON CONFLICT(user_id, track_id) DO NOTHING",
        (user_id, canonical),
    )
    conn.execute(
        "DELETE FROM likes WHERE user_id = ? AND track_id = ?",
        (user_id, canonical),
    )
    return canonical


def clear_dislike(conn: sqlite3.Connection, user_id: str, track_id: str) -> str:
    """Снять дизлайк → нейтрально. Возвращает id канона."""
    canonical = resolve_track_id(conn, track_id)
    conn.execute(
        "DELETE FROM dislikes WHERE user_id = ? AND track_id = ?",
        (user_id, canonical),
    )
    return canonical


def state(conn: sqlite3.Connection, user_id: str, track_id: str) -> str:
    """Текущее состояние пользователя по треку: like | dislike | neutral."""
    canonical = resolve_track_id(conn, track_id)
    if conn.execute(
        "SELECT 1 FROM likes WHERE user_id = ? AND track_id = ?", (user_id, canonical)
    ).fetchone():
        return "like"
    if conn.execute(
        "SELECT 1 FROM dislikes WHERE user_id = ? AND track_id = ?", (user_id, canonical)
    ).fetchone():
        return "dislike"
    return "neutral"


__all__ = [
    "clear_dislike",
    "clear_like",
    "set_dislike",
    "set_like",
    "state",
]
