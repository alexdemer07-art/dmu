"""Личная библиотека DMU. Веб и Subsonic используют одни плейлисты."""

from __future__ import annotations

import secrets
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from .. import models, reactions
from ..db import connect
from ..subsonic import SubsonicError, current_user, ok
from ..tracks import TrackCard, ensure_track, resolve_track_id
from ..users import Principal

router = APIRouter()
rest = APIRouter()


@router.get("/me")
def profile(user: Principal = Depends(current_user)):
    return {"id": user.user_id, "username": user.username, "role": user.role}


class Reaction(BaseModel):
    profile: str | None = None
    track: TrackCard
    mode: Literal["like", "dislike", "neutral"]


@router.post("/reaction")
def react(request: Request, body: Reaction, user: Principal = Depends(current_user)):
    # A queued offline reaction may outlive the session that created it.
    if body.profile is not None and body.profile != user.user_id:
        raise SubsonicError(40)
    with connect(request.app.state.settings.db_path) as conn:
        tid = resolve_track_id(conn, "tr_" + body.track.id)
        if not conn.execute("SELECT 1 FROM tracks WHERE id=?", (tid,)).fetchone():
            tid = ensure_track(conn, body.track)
        if body.mode == "like":
            reactions.set_like(conn, user.user_id, tid)
        elif body.mode == "dislike":
            reactions.set_dislike(conn, user.user_id, tid)
        else:
            reactions.clear_like(conn, user.user_id, tid)
            reactions.clear_dislike(conn, user.user_id, tid)
    return {"track_id": tid}


def _lists(conn, user, pid=None):
    rows = conn.execute(
        """SELECT p.id, p.name, p.updated_at AS changed, COUNT(t.id) AS songCount,
                  COALESCE(SUM(t.duration), 0) AS duration
             FROM playlists p LEFT JOIN playlist_items i ON i.playlist_id=p.id
             LEFT JOIN tracks t ON t.id=i.track_id
            WHERE p.user_id=? AND (? IS NULL OR p.id=?)
            GROUP BY p.id ORDER BY p.updated_at DESC, p.rowid DESC""",
        (user.user_id, pid, pid),
    )
    return [dict(row, owner=user.username) for row in rows]


def _detail(conn, user, pid, *, web=False):
    found = _lists(conn, user, pid)
    if not found:
        raise SubsonicError(70, "Плейлист не найден")
    rows = conn.execute(
        """SELECT t.*, a.name AS artist_name, b.name AS album_name, b.cover_art,
                  l.track_id AS liked
             FROM playlist_items i JOIN tracks t ON t.id=i.track_id
             LEFT JOIN artists a ON a.id=t.artist_id LEFT JOIN albums b ON b.id=t.album_id
             LEFT JOIN likes l ON l.track_id=t.id AND l.user_id=?
            WHERE i.playlist_id=? ORDER BY i.position""",
        (user.user_id, pid),
    )
    if web:
        return dict(found[0], tracks=[
            dict(id=r["id"], title=r["title"], artist=r["artist_name"], artist_id=r["artist_id"],
                 album=r["album_name"], album_id=r["album_id"], cover=r["cover_art"],
                 duration=r["duration"], explicit=bool(r["is_uncensored"]), year=r["year"])
            for r in rows
        ])
    return dict(found[0], entry=[models.child(r, bool(r["liked"])) for r in rows])


class Edit(BaseModel):
    name: str | None = None
    add: list[str] = []
    remove: list[int] = []
    replace: list[str] | None = None


def _change(request, user, pid: str | None, edit: Edit, *, web=False):
    name = edit.name.strip() if edit.name is not None else None
    if (name is not None or pid is None) and (not name or len(name) > 160):
        raise SubsonicError(10, "Нужно название от 1 до 160 символов")
    with connect(request.app.state.settings.db_path) as conn:
        # Индексы удаления относятся к одному снимку до добавления новых песен.
        conn.execute("BEGIN IMMEDIATE")
        if pid is None:
            pid = "pl_" + secrets.token_hex(12)
            conn.execute("INSERT INTO playlists(id,user_id,name) VALUES(?,?,?)",
                         (pid, user.user_id, name))
        elif not conn.execute(
            "UPDATE playlists SET name=COALESCE(?,name),updated_at=datetime('now') "
            "WHERE user_id=? AND id=?", (name, user.user_id, pid)
        ).rowcount:
            raise SubsonicError(70, "Плейлист не найден")
        if edit.add or edit.remove or edit.replace is not None:
            ids = [r[0] for r in conn.execute(
                "SELECT track_id FROM playlist_items WHERE playlist_id=? ORDER BY position", (pid,)
            )]
            removed = set(edit.remove)
            if any(i < 0 or i >= len(ids) for i in removed):
                raise SubsonicError(10, "Недопустимый номер трека")
            keep = [tid for i, tid in enumerate(ids) if i not in removed]
            if edit.replace is not None:
                keep = []
            for raw in (edit.replace or []) + edit.add:
                tid = resolve_track_id(conn, raw)
                if not conn.execute("SELECT 1 FROM tracks WHERE id=?", (tid,)).fetchone():
                    raise SubsonicError(70, "Трек не найден")
                keep.append(tid)
            conn.execute("DELETE FROM playlist_items WHERE playlist_id=?", (pid,))
            conn.executemany("INSERT INTO playlist_items(playlist_id,track_id,position) VALUES(?,?,?)",
                             [(pid, tid, i) for i, tid in enumerate(keep)])
        return _detail(conn, user, pid, web=web)


@router.get("/playlists")
def playlists(request: Request, user: Principal = Depends(current_user)):
    with connect(request.app.state.settings.db_path) as conn:
        return {"playlists": _lists(conn, user)}


@router.get("/playlists/{id}")
def playlist(request: Request, id: str, user: Principal = Depends(current_user)):
    with connect(request.app.state.settings.db_path) as conn:
        return _detail(conn, user, id, web=True)


@router.post("/playlists")
def create(request: Request, body: Edit, user: Principal = Depends(current_user)):
    return _change(request, user, None, body, web=True)


@router.patch("/playlists/{id}")
def update(request: Request, id: str, body: Edit, user: Principal = Depends(current_user)):
    return _change(request, user, id, body, web=True)


@router.delete("/playlists/{id}")
@rest.get("/deletePlaylist")
@rest.get("/deletePlaylist.view")
def delete(request: Request, id: str, user: Principal = Depends(current_user)):
    with connect(request.app.state.settings.db_path) as conn:
        if not conn.execute("DELETE FROM playlists WHERE id=? AND user_id=?", (id, user.user_id)).rowcount:
            raise SubsonicError(70, "Плейлист не найден")
    return ok()


@rest.get("/getPlaylists")
@rest.get("/getPlaylists.view")
def get_playlists(request: Request, user: Principal = Depends(current_user)):
    items = playlists(request, user)["playlists"]
    return ok({"playlists": {"playlist": items} if items else {}})


@rest.get("/getPlaylist")
@rest.get("/getPlaylist.view")
def get_playlist(request: Request, id: str, user: Principal = Depends(current_user)):
    with connect(request.app.state.settings.db_path) as conn:
        return ok({"playlist": _detail(conn, user, id)})


@rest.get("/createPlaylist")
@rest.get("/createPlaylist.view")
@rest.post("/createPlaylist")
@rest.post("/createPlaylist.view")
async def create_playlist(request: Request, user: Principal = Depends(current_user)):
    params = request.query_params
    if request.method == "POST":
        from starlette.datastructures import QueryParams
        params = QueryParams(await request.body())
    songs = params.getlist("songId")
    edit = Edit(name=params.get("name"), replace=songs)
    return ok({"playlist": _change(request, user, params.get("playlistId"), edit)})


@rest.get("/updatePlaylist")
@rest.get("/updatePlaylist.view")
def update_playlist(request: Request, playlistId: str, user: Principal = Depends(current_user)):
    params = request.query_params
    try:
        removed = [int(i) for i in params.getlist("songIndexToRemove")]
    except ValueError:
        raise SubsonicError(10, "Недопустимый номер трека") from None
    edit = Edit(name=params.get("name"), add=params.getlist("songIdToAdd"), remove=removed)
    _change(request, user, playlistId, edit)
    return ok()
