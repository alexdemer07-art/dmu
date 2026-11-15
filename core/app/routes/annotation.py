"""Лайки и история прослушивания. Это данные, которые живут на VPS, а не на ПК.

Всё личное: лайк и прослушивание пишутся от имени того, кто пришёл, а не
«вообще». Поэтому каждая запись здесь требует принципала из авторизации.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..db import connect
from ..subsonic import SubsonicError, current_user, ok
from ..users import Principal

router = APIRouter()


@router.get("/star.view")
@router.get("/star")
def star(
    request: Request,
    id: str | None = None,
    albumId: str | None = None,
    user: Principal = Depends(current_user),
) -> object:
    if not id:
        # Альбомы и исполнители пока не лайкаем: у нас лайк = «хочу этот трек офлайн».
        if albumId:
            return ok()
        raise SubsonicError(10, "Required parameter is missing: id")

    with connect(request.app.state.settings.db_path) as conn:
        exists = conn.execute("SELECT 1 FROM tracks WHERE id = ?", (id,)).fetchone()
        if exists is None:
            raise SubsonicError(70, f"Song not found: {id}")
        conn.execute(
            "INSERT OR IGNORE INTO likes(user_id, track_id) VALUES(?, ?)", (user.user_id, id)
        )

    return ok()


@router.get("/unstar.view")
@router.get("/unstar")
def unstar(
    request: Request,
    id: str | None = None,
    albumId: str | None = None,
    user: Principal = Depends(current_user),
) -> object:
    if not id:
        if albumId:
            return ok()
        raise SubsonicError(10, "Required parameter is missing: id")

    with connect(request.app.state.settings.db_path) as conn:
        conn.execute("DELETE FROM likes WHERE user_id = ? AND track_id = ?", (user.user_id, id))

    return ok()


@router.get("/scrobble.view")
@router.get("/scrobble")
def scrobble(
    request: Request,
    id: str | None = None,
    time: str | None = None,
    submission: bool = True,
    user: Principal = Depends(current_user),
) -> object:
    if not id:
        raise SubsonicError(10, "Required parameter is missing: id")

    with connect(request.app.state.settings.db_path) as conn:
        exists = conn.execute("SELECT 1 FROM tracks WHERE id = ?", (id,)).fetchone()
        if exists is None:
            raise SubsonicError(70, f"Song not found: {id}")
        conn.execute(
            "INSERT INTO plays(user_id, track_id, completed) VALUES(?, ?, ?)",
            (user.user_id, id, 1 if submission else 0),
        )

    return ok()
