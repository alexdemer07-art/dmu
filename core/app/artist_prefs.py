"""Предпочтения по артисту: «чаще этого» и «не играть этого».

Зачем отдельная таблица, а не лайк/дизлайк: человек в меню трека говорит про
**исполнителя**, а не про конкретную песню. Дизлайк живёт на треке и в волне
превращается в «минус один трек»; здесь — «этого артиста мне не предлагай» и
«этого артиста показывай чаще».

Один режим на пару (пользователь, артист): `more` или `mute`. Повторное
нажатие с тем же режимом — идемпотентно, смена режима — перезапись.
"""

from __future__ import annotations

import sqlite3

MORE = "more"
MUTE = "mute"
MODES = (MORE, MUTE)


def _bare(value: str) -> str:
    raw = str(value or "").strip()
    return raw[3:] if raw.startswith("ar_") else raw


def set_pref(conn: sqlite3.Connection, user_id: str, artist_id: str, mode: str) -> str:
    """Ставит режим артисту. Возвращает нормализованный id артиста."""
    if mode not in MODES:
        raise ValueError(f"режим {mode!r} не поддерживается: только {MODES}")
    artist = _bare(artist_id)
    if not artist:
        raise ValueError("нужен artist_id")
    conn.execute(
        "INSERT INTO artist_prefs(user_id, artist_id, mode) VALUES(?, ?, ?) "
        "ON CONFLICT(user_id, artist_id) DO UPDATE SET mode = excluded.mode",
        (user_id, artist, mode),
    )
    return artist


def clear_pref(conn: sqlite3.Connection, user_id: str, artist_id: str) -> bool:
    """Убирает предпочтение. `True` — было что убирать."""
    cursor = conn.execute(
        "DELETE FROM artist_prefs WHERE user_id = ? AND artist_id = ?",
        (user_id, _bare(artist_id)),
    )
    return cursor.rowcount > 0


def read_prefs(db_path, user_id: str) -> tuple[set[str], set[str]]:
    """`(muted, more)` — голые Deezer-id артистов."""
    from .db import connect

    muted: set[str] = set()
    more: set[str] = set()
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT artist_id, mode FROM artist_prefs WHERE user_id = ?", (user_id,)
        ).fetchall()
    for row in rows:
        if row["mode"] == MUTE:
            muted.add(_bare(row["artist_id"]))
        elif row["mode"] == MORE:
            more.add(_bare(row["artist_id"]))
    return muted, more


__all__ = ["MORE", "MUTE", "MODES", "clear_pref", "read_prefs", "set_pref"]
