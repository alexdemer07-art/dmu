"""Лайки и история прослушивания. Это данные, которые живут на VPS, а не на ПК.

Всё личное: лайк и прослушивание пишутся от имени того, кто пришёл, а не
«вообще». Поэтому каждая запись здесь требует принципала из авторизации.
"""

from __future__ import annotations

import datetime as dt
import logging

from fastapi import APIRouter, Depends, Request

from .. import listens, reactions, stats
from ..db import connect
from ..subsonic import SubsonicError, current_user, ok
from ..tracks import resolve_track_id
from ..users import Principal

log = logging.getLogger("dmu.annotation")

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
        canonical = resolve_track_id(conn, id)
        exists = conn.execute("SELECT 1 FROM tracks WHERE id = ?", (canonical,)).fetchone()
        if exists is None:
            raise SubsonicError(70, f"Song not found: {id}")
        reactions.set_like(conn, user.user_id, canonical)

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
        reactions.clear_like(conn, user.user_id, id)

    return ok()


def _require_track(conn, track_id: str) -> str:
    """Канонический id существующего трека; иначе — ошибка 70, как у скроббла.

    Старый id удалённого дубля разворачивается через `track_aliases`: клиент с
    кэшем выдачи продолжает работать, а запрет/лайк ложится на канон.
    """
    canonical = resolve_track_id(conn, track_id)
    if conn.execute("SELECT 1 FROM tracks WHERE id = ?", (canonical,)).fetchone() is None:
        raise SubsonicError(70, f"Song not found: {track_id}")
    return canonical


@router.get("/dislike.view")
@router.get("/dislike")
def dislike(
    request: Request,
    id: str | None = None,
    user: Principal = Depends(current_user),
) -> object:
    """«Не нравится» — постоянный запрет, а не минус-лайк.

    Идемпотентно: второе нажатие не создаёт вторую строку и не падает. Снятие
    запрета — отдельный метод, чтобы клиент не угадывал по состоянию.
    """
    if not id:
        raise SubsonicError(10, "Required parameter is missing: id")

    with connect(request.app.state.settings.db_path) as conn:
        canonical = _require_track(conn, id)
        reactions.set_dislike(conn, user.user_id, canonical)

    return ok()


@router.get("/undislike.view")
@router.get("/undislike")
def undislike(
    request: Request,
    id: str | None = None,
    user: Principal = Depends(current_user),
) -> object:
    """Снимает запрет. Отсутствие строки — не ошибка: цель достигнута."""
    if not id:
        raise SubsonicError(10, "Required parameter is missing: id")

    with connect(request.app.state.settings.db_path) as conn:
        canonical = _require_track(conn, id)
        reactions.clear_dislike(conn, user.user_id, canonical)

    return ok()


def _close_previous_phone_play(conn, request: Request, user: Principal, current_id: str) -> None:
    """Закрывает предыдущий телефонный скробл, когда начался новый трек.

    Зачем: Tempus и DSub шлют только `submission=false` («начал играть») и про
    конец трека не сообщают вовсе. Без этой пары телефон в журнал не попадает
    никогда — что и было видно на боевом: 34 `plays` и ноль `listens`.

    Правила, чтобы не наврать в плюс:

    * закрываем ровно одну строку — ту, что была до текущей, и только если её
      ещё не закрывали (совпадение по `track_id` + `played_at`);
    * `played_at` берём из самого скробла, а не из «сейчас»: иначе трек,
      доигранный в 23:58, попал бы в следующий день;
    * давность — не больше шести часов: вчерашний скробл не должен оживать
      полноценным прослушиванием;
    * `completed=true` не трогаем: такие уже зачтены как целый трек;
    * повтор того же трека зачитываем только если между скроблами прошла хотя
      бы его длительность — иначе двойной пинг на старте дал бы два трека.
    """
    previous = conn.execute(
        "SELECT track_id, played_at, completed FROM plays "
        "WHERE user_id = ? AND played_at >= datetime('now', '-6 hours') "
        "ORDER BY id DESC LIMIT 1",
        (user.user_id,),
    ).fetchone()
    if previous is None or previous["completed"]:
        return

    track = conn.execute(
        "SELECT duration FROM tracks WHERE id = ?", (previous["track_id"],)
    ).fetchone()
    duration = track["duration"] if track is not None else None
    if not duration:
        return

    if previous["track_id"] == current_id:
        played = conn.execute(
            "SELECT julianday('now') - julianday(?) AS gap", (previous["played_at"],)
        ).fetchone()["gap"]
        if played is None or played * 86400 < duration:
            return

    closed = conn.execute(
        "SELECT 1 FROM listens WHERE user_id = ? AND track_id = ? AND played_at = ?",
        (user.user_id, previous["track_id"], previous["played_at"]),
    ).fetchone()
    if closed is not None:
        return

    # Сколько человек реально проиграл: от старта до следующего скробла. Раньше
    # здесь писалась полная длительность — «верхняя оценка» для дашборда, но для
    # волны она вредна: скип на пятой секунде становился прослушиванием.
    # Разрыв при этом уже посчитан выше — глупо его выбрасывать.
    gap_row = conn.execute(
        "SELECT julianday('now') - julianday(?) AS gap", (previous["played_at"],)
    ).fetchone()
    raw_seconds = max(0.0, float(gap_row["gap"] or 0.0) * 86400)
    listened = int(min(raw_seconds, float(duration)))
    # Дослушанным считаем только правдоподобный разрыв: пауза на полчаса
    # посреди трека — это не «дослушал», это «ушёл».
    completed = listened >= duration - 5 and raw_seconds <= duration * 1.5

    if listened <= 0:
        return

    stamp = dt.datetime.strptime(previous["played_at"][:19], "%Y-%m-%d %H:%M:%S")
    moment = stamp.replace(tzinfo=dt.timezone.utc)
    listens.record(
        conn,
        user.user_id,
        track_id=previous["track_id"],
        seconds=listened,
        completed=completed,
        source=listens.SOURCE_PHONE,
        device=listens.device_label(request.headers.get("user-agent")),
        now=moment,
    )
    if listened >= stats.MIN_PLAY_SECONDS:
        try:
            stats.record_play(
                conn,
                user.user_id,
                previous["track_id"],
                moment=moment,
                seconds_fallback=listened,
            )
        except Exception:  # noqa: BLE001 — статистика не должна ронять скроббл
            log.exception("не удалось записать телефонное прослушивание в stats_daily")


@router.get("/scrobble.view")
@router.get("/scrobble")
def scrobble(
    request: Request,
    id: str | None = None,
    time: str | None = None,
    submission: bool = True,
    reportsTime: bool = False,
    user: Principal = Depends(current_user),
) -> object:
    if not id:
        raise SubsonicError(10, "Required parameter is missing: id")

    with connect(request.app.state.settings.db_path) as conn:
        canonical = resolve_track_id(conn, id)
        found = conn.execute(
            "SELECT duration FROM tracks WHERE id = ?", (canonical,)
        ).fetchone()
        if found is None:
            raise SubsonicError(70, f"Song not found: {id}")
        # Сначала закрываем предыдущий трек — до вставки текущего, иначе
        # «предыдущей» окажется та же самая строка.
        if not submission:
            _close_previous_phone_play(conn, request, user, canonical)
        conn.execute(
            "INSERT INTO plays(user_id, track_id, completed) VALUES(?, ?, ?)",
            (user.user_id, canonical, 1 if submission else 0),
        )
        # Subsonic не передаёт, сколько человек слушал, а без этого дашборд
        # считал бы только веб. `submission=true` — «трек доигран», поэтому
        # замеряем его целиком по длительности из каталога. Скип на 80 %
        # зачтётся как полный трек: это верхняя оценка, и она названа вслух
        # в дизайне. Трек без длительности не угадываем — не пишем вовсе.
        # Наши приложения ставят `reportsTime=true`: они сами шлют точные
        # секунды в `/api/listens`, и оценка здесь дала бы двойной счёт.
        if submission and found["duration"] and not reportsTime:
            listens.record(
                conn,
                user.user_id,
                track_id=canonical,
                seconds=found["duration"],
                completed=True,
                source=listens.SOURCE_PHONE,
                device=listens.device_label(request.headers.get("user-agent")),
            )
            try:
                stats.record_play(
                    conn,
                    user.user_id,
                    canonical,
                    seconds_fallback=found["duration"],
                )
            except Exception:  # noqa: BLE001
                log.exception("не удалось записать scrobble в stats_daily")

    return ok()
