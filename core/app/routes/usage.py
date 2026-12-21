"""Замеры прослушивания и сводка для дашборда владельца.

Две двери, один журнал:

- `POST /api/listens` — веб-плеер присылает пакет проигранного медиавремени.
  Открыт любому вошедшему: это его собственный замер, и чужого он записать
  не может — `user_id` берётся из сессии, а не из тела.
- `GET /api/admin/stats` — сводка, только роль `owner`. Остальным 403, а не
  пустой ответ: «нет прав» и «нет данных» не должны выглядеть одинаково.

Метку устройства считает сервер по `User-Agent`: клиент, который сам решает,
как он называется, врёт без злого умысла, а одна точка правды дешевле.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from .. import listens, stats
from ..db import connect
from ..subsonic import SubsonicError, current_user, ok
from ..users import Principal

router = APIRouter()
log = logging.getLogger("dmu.usage")


class ListenBody(BaseModel):
    """Тело замера. `seconds` намеренно без строгого типа.

    Pydantic на `"abc"` ответил бы 422 чужим форматом, а веб разбирает `/api`
    одним Subsonic-конвертом. Поэтому проверку длительности делает
    `listens.record`, а мусор возвращается кодом 10, как любая кривая команда.
    """

    seconds: Any = None
    track_id: str | None = None
    completed: bool = False
    source: str | None = None
    # Клиент выставляет один раз, когда трек реально проиграл ≥30 секунд:
    # именно это событие попадает в постоянную статистику, а не каждый пакет.
    qualified: bool = False


@router.post("/listens")
def submit_listen(
    request: Request,
    body: ListenBody,
    user: Principal = Depends(current_user),
) -> object:
    source = body.source or listens.SOURCE_WEB
    if source not in listens.SOURCES:
        raise SubsonicError(10, "Неизвестный источник прослушивания")

    # Счётчик по человеку: замер — это два пакета в минуту, а не поток.
    if not request.app.state.listen_limiter.allow(user.user_id):
        raise SubsonicError(50, "Слишком много замеров, попробуй позже")

    with connect(request.app.state.settings.db_path) as conn:
        recorded = listens.record(
            conn,
            user.user_id,
            seconds=body.seconds,
            source=source,
            track_id=body.track_id,
            completed=body.completed,
            device=listens.device_label(request.headers.get("user-agent")),
        )
        if recorded and body.qualified and body.track_id:
            # Статистика — best-effort: её сбой не должен превращать уже
            # записанный замер плеера в ошибку.
            try:
                stats.record_play(
                    conn,
                    user.user_id,
                    body.track_id,
                    seconds_fallback=body.seconds,
                )
            except Exception:  # noqa: BLE001
                log.exception("не удалось записать прослушивание в stats_daily")
    if not recorded:
        raise SubsonicError(10, "Некорректная длительность прослушивания")
    return ok({"recorded": True})


@router.get("/stats/me")
def my_stats(
    request: Request,
    period: str = "month",
    user: Principal = Depends(current_user),
) -> object:
    """Личная статистика прослушивания: только для того, кто вошёл."""
    try:
        with connect(request.app.state.settings.db_path) as conn:
            return stats.summary(conn, user.user_id, period)
    except ValueError:
        raise SubsonicError(10, "Неизвестный период статистики") from None


@router.get("/admin/stats")
def admin_stats(
    request: Request,
    days: int = listens.KEEP_DAYS,
    user: Principal = Depends(current_user),
) -> object:
    # Роль проверяем здесь, а не отдельной зависимостью: сводка — единственное
    # место, где нужен владелец, и держать её рядом с запросом честнее.
    if not user.is_owner:
        raise HTTPException(status_code=403, detail="только владелец")

    with connect(request.app.state.settings.db_path) as conn:
        return listens.summary(conn, days=days)
