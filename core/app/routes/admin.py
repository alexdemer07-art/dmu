"""Дашборд владельца. Секрет приглашения выдаётся только в ответе на создание."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from .. import invites, listens, users
from ..db import connect
from ..subsonic import current_user
from ..users import Principal


def owner(response: Response, user: Principal = Depends(current_user)) -> Principal:
    if not user.is_owner:
        raise HTTPException(403, "Управлять сервером может только владелец")
    response.headers["Cache-Control"] = "private, no-store"
    return user


router = APIRouter(prefix="/admin", dependencies=[Depends(owner)])


@router.get("/stats")
def admin_stats(request: Request, days: int = listens.KEEP_DAYS) -> dict:
    with connect(request.app.state.settings.db_path) as conn:
        return listens.summary(conn, days=days)


class AccessChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["disable", "enable", "logout"]


@router.post("/users/{user_id}/access")
def change_access(request: Request, user_id: str, body: AccessChange) -> dict:
    with connect(request.app.state.settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Слушатель не найден")
        if row["role"] != users.USER_ROLE:
            raise HTTPException(403, "Доступ владельца защищён")
        if body.action == "logout":
            closed = users.close_sessions(conn, user_id)
        else:
            closed = users.set_disabled(conn, user_id, body.action == "disable")
        return {"closed": closed}


class Invitation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ttl_hours: int = Field(default=invites.DEFAULT_TTL_HOURS, ge=1, le=24 * 30)
    max_uses: int = Field(default=invites.DEFAULT_MAX_USES, ge=1, le=invites.MAX_MAX_USES)


@router.get("/invites")
def list_invites(request: Request) -> dict:
    settings = request.app.state.settings
    with connect(settings.db_path) as conn:
        rows = conn.execute(
            "SELECT id, role, created_at, expires_at, revoked_at, uses, max_uses "
            "FROM invites ORDER BY created_at DESC, rowid DESC"
        )
        return {
            "open_registration": settings.open_registration,
            "invites": [dict(row, active=invites.invite_usable(row)) for row in rows],
        }


@router.post("/invites", status_code=201)
def issue_invite(request: Request, body: Invitation, user: Principal = Depends(owner)) -> dict:
    settings = request.app.state.settings
    with connect(settings.db_path) as conn:
        invite_id, code = invites.create_invite(
            conn, user.user_id, max_uses=body.max_uses, ttl_hours=body.ttl_hours
        )
    return {"id": invite_id, "url": invites.invite_url(code, settings.public_url or "")}


@router.delete("/invites/{invite_id}")
def revoke(request: Request, invite_id: str) -> dict:
    with connect(request.app.state.settings.db_path) as conn:
        if not invites.revoke_invite(conn, invite_id):
            raise HTTPException(404, "Приглашение не найдено или уже отозвано")
    return {"revoked": True}
