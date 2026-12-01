"""Что человек сделал с треками — для волны, а не для графика.

Дашборд отвечает на вопрос «сколько слушали», волне нужно другое: «что
сработало, а что бросили». Поэтому одни и те же строки `listens` здесь читаются
как действия: дослушал, дослушал наполовину, скипнул.

Порог скипа в 30 секунд — не случайное число: за первые полминуты человек
понимает, что это не то, а всё, что дольше, уже осознанный выбор. Телефон
присылает `completed` от `submission=true` (это «прошло больше половины или
четыре минуты»), веб — пакеты реального медиавремени; оба сводятся к одной
трёхступенчатой шкале.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path
from typing import Any

from .db import connect

# Меньше полуминуты — бросил. Порог из дизайна волны.
MIN_SKIP_SECONDS = 30
# Почти вся длительность — считаем, что дослушал: секунды в журнале округляются.
FULL_SHARE = 0.9
# Окно действий: дальше двух месяцев вкус всё равно почти не значит.
ACTION_DAYS = 90

_STAMP = "%Y-%m-%d %H:%M:%S"


def bare_artist(value: Any) -> str:
    """`ar_27` → `27`: вкус, кандидаты и сессия говорят на одном языке.

    В базе артист зовётся `ar_<deezer id>`, а карточки Deezer приходят с голым
    числом. Смешать их — значит получить профиль, который молча ничего не
    находит.
    """
    raw = str(value or "").strip()
    return raw[3:] if raw.startswith("ar_") else raw


def classify(seconds: Any, duration: Any, completed: Any) -> str:
    """`skip` | `half` | `full` — одна шкала для веба и телефона."""
    played = max(0, int(seconds or 0))
    total = int(duration or 0)
    if completed:
        return "full"
    if total and played >= total * FULL_SHARE:
        return "full"
    if played >= MIN_SKIP_SECONDS:
        return "half"
    return "skip"


def _stamp(moment: dt.datetime) -> str:
    if moment.tzinfo is not None:
        moment = moment.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return moment.strftime(_STAMP)


def _age_days(played_at: str, now: dt.datetime) -> float:
    try:
        then = dt.datetime.strptime(str(played_at)[:19], _STAMP).replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError):
        return float(ACTION_DAYS)
    return max(0.0, (now - then).total_seconds() / 86400)


def read_actions(
    db_path: Path,
    user_id: str,
    *,
    now: dt.datetime | None = None,
    days: int = ACTION_DAYS,
) -> list[dict]:
    """Прослушивания пользователя как действия для профиля вкуса.

    Строки без трека или без артиста пропускаем: превью до резолва живёт в
    журнале с пустым `track_id`, и вкуса в нём нет.
    """
    moment = now or dt.datetime.now(dt.timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)

    window = f"-{max(1, int(days))} days"
    with connect(db_path) as conn:
        rows = list(
            conn.execute(
                """
                SELECT l.track_id, l.seconds, l.completed, l.played_at,
                       t.artist_id, t.duration
                  FROM listens l
                  JOIN tracks t ON t.id = l.track_id
                 WHERE l.user_id = ?
                   AND l.played_at >= datetime(?, ?)
                   AND t.artist_id IS NOT NULL
                 ORDER BY l.played_at DESC
                """,
                (user_id, _stamp(moment), window),
            )
        )

    return [
        {
            "track_id": row["track_id"],
            "artist_id": bare_artist(row["artist_id"]),
            "kind": classify(row["seconds"], row["duration"], row["completed"]),
            "age_days": _age_days(row["played_at"], moment),
            "seconds": int(row["seconds"] or 0),
        }
        for row in rows
    ]


def likes_as_actions(db_path: Path, user_id: str, *, now: dt.datetime | None = None) -> list[dict]:
    """Лайки как действия: то же ведро «сработало», но без секунд.

    Лайк ставится редко и живёт долго, поэтому окна у него нет: старый лайк
    всё ещё говорит о вкусе, просто весит меньше (затухание считает профиль).
    """
    moment = now or dt.datetime.now(dt.timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.timezone.utc)

    with connect(db_path) as conn:
        rows = list(
            conn.execute(
                """
                SELECT l.track_id, l.created_at, t.artist_id
                  FROM likes l
                  JOIN tracks t ON t.id = l.track_id
                 WHERE l.user_id = ? AND t.artist_id IS NOT NULL
                """,
                (user_id,),
            )
        )

    return [
        {
            "track_id": row["track_id"],
            "artist_id": bare_artist(row["artist_id"]),
            "kind": "like",
            "age_days": _age_days(row["created_at"], moment),
            "seconds": 0,
        }
        for row in rows
    ]


__all__ = [
    "ACTION_DAYS",
    "FULL_SHARE",
    "MIN_SKIP_SECONDS",
    "bare_artist",
    "classify",
    "likes_as_actions",
    "read_actions",
]
