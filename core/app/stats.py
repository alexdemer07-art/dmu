"""Личная статистика прослушивания: постоянный дневной агрегат, а не сырые пакеты.

Зачем отдельно от `listens`: журнал живёт 30 дней и нужен дашборду/волне, а
экрану «Статистика прослушивания» нужны неделя, месяц, год и сравнение вкусов.
Считаем не «честные секунды», а засчитанные прослушивания: трек, который реально
играл ≥30 секунд, добавляет один play и длительность из каталога.

Таблицы:
- `stats_daily` — одна строка (пользователь, день по МСК, трек) на 400 дней;
- `stats_monthly` — свёртка старше 400 дней навсегда (компактная история).

День по Москве (+3), как в `listens.py`: все пользователи сервиса в одной зоне,
а UTC-«сегодня» уезжало бы на три часа.
"""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3
from typing import Any

from . import track_genres
from .listens import DAY_OFFSET_HOURS
from .tracks import resolve_track_id

log = logging.getLogger("dmu.stats")

MIN_PLAY_SECONDS = 30
DAILY_KEEP_DAYS = 400
PERIODS = ("week", "month", "year")
UNKNOWN_GENRE = "Без жанра"
TOP_LIMIT = 10
GENRE_LIMIT = 5

# Сессия телефонного скролла/пауз: разрыв больше пяти минут считаем новым
# запуском трека. Это только best-effort для бэкфилла, не для живого счёта.
SESSION_GAP_SECONDS = 300

_BACKFILL_KEY = "stats_backfill_v1"
_ROLLUP_DAY_KEY = "stats_rolled_day"
_STAMP = "%Y-%m-%d %H:%M:%S"


def _utc(moment: dt.datetime | None = None) -> dt.datetime:
    if moment is None:
        return dt.datetime.now(dt.timezone.utc)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(dt.timezone.utc)


def _stamp(moment: dt.datetime | None = None) -> str:
    return _utc(moment).replace(tzinfo=None).strftime(_STAMP)


def _msk_date(moment: dt.datetime | None = None) -> dt.date:
    return (_utc(moment) + dt.timedelta(hours=DAY_OFFSET_HOURS)).date()


def _parse_stamp(value: Any) -> dt.datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = dt.datetime.strptime(raw[:19], _STAMP)
    except ValueError:
        return None
    return parsed.replace(tzinfo=dt.timezone.utc)


def _start_of(period: str, day: dt.date) -> dt.date:
    if period == "week":
        return day - dt.timedelta(days=day.weekday())
    if period == "month":
        return day.replace(day=1)
    return day.replace(month=1, day=1)


def _previous_start(period: str, start: dt.date) -> dt.date:
    if period == "week":
        return start - dt.timedelta(days=7)
    if period == "month":
        prev_last = start - dt.timedelta(days=1)
        return prev_last.replace(day=1)
    return start.replace(year=start.year - 1)


def period_bounds(period: str, today: dt.date) -> dict[str, Any]:
    """Границы календарного периода и аналогичного отрезка прошлого периода.

    Прошлый отрезок — не весь прошлый месяц, а столько же дней от его начала:
    1–22 декабря честно сравнивать с 1–22 ноября, а не с полным ноябрём.
    """
    key = str(period or "").strip().lower()
    if key not in PERIODS:
        raise ValueError(f"неизвестный период: {period!r}")
    start = _start_of(key, today)
    length = (today - start).days + 1
    prev_start = _previous_start(key, start)
    prev_end = prev_start + dt.timedelta(days=length - 1)
    last_before = start - dt.timedelta(days=1)
    if prev_end > last_before:
        prev_end = last_before
    return {
        "period": key,
        "start": start,
        "end": today,
        "prev_start": prev_start,
        "prev_end": prev_end,
    }


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        is not None
    )


def _ensure_meta(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")


def _meta_get(conn: sqlite3.Connection, key: str) -> str | None:
    if not _table_exists(conn, "meta"):
        return None
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row is not None and row["value"] is not None else None


def _meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    _ensure_meta(conn)
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _duration_map(conn: sqlite3.Connection, track_ids: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    unique = list(dict.fromkeys(item for item in track_ids if item))
    for start in range(0, len(unique), 400):
        chunk = unique[start : start + 400]
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT id, duration FROM tracks WHERE id IN ({marks})", chunk
        ).fetchall():
            try:
                value = int(row["duration"] or 0)
            except (TypeError, ValueError):
                value = 0
            if value > 0:
                out[str(row["id"])] = value
    return out


def _add_daily(
    conn: sqlite3.Connection,
    user_id: str,
    day: str,
    track_id: str,
    plays: int,
    seconds: int,
) -> None:
    conn.execute(
        "INSERT INTO stats_daily(user_id, day, track_id, plays, seconds) "
        "VALUES(?, ?, ?, ?, ?) "
        "ON CONFLICT(user_id, day, track_id) DO UPDATE SET "
        "plays = stats_daily.plays + excluded.plays, "
        "seconds = stats_daily.seconds + excluded.seconds",
        (user_id, day, track_id, max(0, int(plays)), max(0, int(seconds))),
    )


def record_play(
    conn: sqlite3.Connection,
    user_id: str,
    track_id: str | None,
    *,
    moment: dt.datetime | None = None,
    seconds_fallback: Any = None,
) -> bool:
    """Засчитать прослушивание трека (≥30 с) в дневной агрегат.

    Возвращает False только для пустого пользователя/трека. Длительность — из
    каталога; если её нет, используется переданный fallback (секунды пакета).
    Ошибки записи наружу не превращаются в падение плеера: вызывающий ловит их
    сам, а здесь только чистая запись.
    """
    tid = str(track_id or "").strip()
    uid = str(user_id or "").strip()
    if not tid or not uid:
        return False
    canonical = resolve_track_id(conn, tid)
    now = _utc(moment)
    row = conn.execute(
        "SELECT duration FROM tracks WHERE id = ?", (canonical,)
    ).fetchone()
    duration = 0
    if row is not None:
        try:
            duration = int(row["duration"] or 0)
        except (TypeError, ValueError):
            duration = 0
    if duration <= 0:
        try:
            duration = int(seconds_fallback or 0)
        except (TypeError, ValueError):
            duration = 0
    if duration < 0:
        duration = 0
    _add_daily(conn, uid, _msk_date(now).isoformat(), canonical, 1, duration)
    maybe_rollup(conn, now=now)
    return True


def rollup(conn: sqlite3.Connection, *, now: dt.datetime | None = None) -> int:
    """Переносит дневные строки старше окна в месячные и удаляет их.

    Одна транзакционная операция: сначала upsert в `stats_monthly`, только потом
    DELETE из `stats_daily`. Повторный вызов безопасен: удалять уже нечего.
    """
    today = _msk_date(now)
    cutoff = (today - dt.timedelta(days=DAILY_KEEP_DAYS)).isoformat()
    rows = conn.execute(
        "SELECT user_id, substr(day, 1, 7) AS month, track_id, "
        " SUM(plays) AS plays, SUM(seconds) AS seconds "
        "FROM stats_daily WHERE day < ? "
        "GROUP BY user_id, month, track_id",
        (cutoff,),
    ).fetchall()
    for row in rows:
        conn.execute(
            "INSERT INTO stats_monthly(user_id, month, track_id, plays, seconds) "
            "VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, month, track_id) DO UPDATE SET "
            "plays = stats_monthly.plays + excluded.plays, "
            "seconds = stats_monthly.seconds + excluded.seconds",
            (
                row["user_id"],
                row["month"],
                row["track_id"],
                int(row["plays"] or 0),
                int(row["seconds"] or 0),
            ),
        )
    if rows:
        conn.execute("DELETE FROM stats_daily WHERE day < ?", (cutoff,))
    return len(rows)


def maybe_rollup(conn: sqlite3.Connection, *, now: dt.datetime | None = None) -> int:
    """Свёртка не чаще раза в день по МСК: флаг дня лежит в `meta`."""
    today = _msk_date(now).isoformat()
    if _meta_get(conn, _ROLLUP_DAY_KEY) == today:
        return 0
    moved = rollup(conn, now=now)
    _meta_set(conn, _ROLLUP_DAY_KEY, today)
    return moved


def _empty_bucket() -> dict[str, Any]:
    return {
        "tracks": {},
        "artists": {},
        "genres": {},
        "seconds": 0,
        "plays": 0,
        "unique_track_ids": set(),
        "unique_artist_keys": set(),
        "days": {},
    }


def _add_to_bucket(
    bucket: dict[str, Any],
    *,
    day: str,
    track_id: str,
    plays: int,
    seconds: int,
    title: str | None,
    artist_id: str | None,
    artist_name: str | None,
    duration: int | None,
) -> None:
    plays = int(plays or 0)
    seconds = int(seconds or 0)
    bucket["seconds"] += seconds
    bucket["plays"] += plays
    bucket["unique_track_ids"].add(track_id)
    track = bucket["tracks"].get(track_id)
    if track is None:
        track = {
            "track_id": track_id,
            "title": (title or "").strip() or "неизвестный трек",
            "artist": (artist_name or "").strip(),
            "artist_id": artist_id,
            "duration": int(duration or 0),
            "plays": 0,
            "seconds": 0,
        }
        bucket["tracks"][track_id] = track
    track["plays"] += plays
    track["seconds"] += seconds
    if duration and not track["duration"]:
        track["duration"] = int(duration)

    artist_key = artist_id or ((artist_name or "").strip() or None)
    if artist_key:
        bucket["unique_artist_keys"].add(artist_key)
        artist = bucket["artists"].get(artist_key)
        if artist is None:
            artist = {
                "artist_id": artist_id,
                "name": (artist_name or "").strip() or "без артиста",
                "plays": 0,
                "seconds": 0,
            }
            bucket["artists"][artist_key] = artist
        artist["plays"] += plays
        artist["seconds"] += seconds
    bucket["days"][day] = bucket["days"].get(day, 0) + seconds


def _round_share(value: float) -> float:
    return round(float(value), 4)


def _share(seconds: int, total: int) -> float:
    return (seconds / total) if total > 0 else 0.0


def summary(
    conn: sqlite3.Connection,
    user_id: str,
    period: str = "month",
    *,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Снимок личной статистики за календарный период (по МСК)."""
    moment = _utc(now)
    today = _msk_date(moment)
    bounds = period_bounds(period, today)
    key = bounds["period"]
    start, end = bounds["start"], bounds["end"]
    prev_start, prev_end = bounds["prev_start"], bounds["prev_end"]
    today_s = today.isoformat()

    maybe_rollup(conn, now=moment)

    rows = conn.execute(
        "SELECT s.track_id, s.day, s.plays, s.seconds, "
        "       t.title AS title, t.duration AS duration, t.artist_id AS artist_id, "
        "       ar.name AS artist_name "
        "FROM stats_daily s "
        "LEFT JOIN tracks t ON t.id = s.track_id "
        "LEFT JOIN artists ar ON ar.id = t.artist_id "
        "WHERE s.user_id = ? AND s.day >= ? AND s.day <= ? "
        "ORDER BY s.day, s.track_id",
        (user_id, prev_start.isoformat(), end.isoformat()),
    ).fetchall()

    current = _empty_bucket()
    previous = _empty_bucket()
    for row in rows:
        day = str(row["day"])
        target = None
        if start.isoformat() <= day <= end.isoformat():
            target = current
        elif prev_start.isoformat() <= day <= prev_end.isoformat():
            target = previous
        if target is None:
            continue
        _add_to_bucket(
            target,
            day=day,
            track_id=str(row["track_id"]),
            plays=row["plays"],
            seconds=row["seconds"],
            title=row["title"],
            artist_id=row["artist_id"],
            artist_name=row["artist_name"],
            duration=row["duration"],
        )

    # Жанры — эффективный primary-жанр каждого трека, пакетно по обоим периодам.
    all_track_ids = set(current["tracks"]) | set(previous["tracks"])
    genre_by_track = track_genres.effective_primary_genres(conn, sorted(all_track_ids))
    for bucket in (current, previous):
        genres: dict[str, int] = {}
        for track in bucket["tracks"].values():
            name = genre_by_track.get(track["track_id"]) or UNKNOWN_GENRE
            genres[name] = genres.get(name, 0) + int(track["seconds"] or 0)
        bucket["genres"] = genres

    curr_total = current["seconds"]
    prev_total = previous["seconds"]
    top_genres: list[dict[str, Any]] = []
    for name, seconds in sorted(
        current["genres"].items(), key=lambda item: (-item[1], item[0])
    )[:GENRE_LIMIT]:
        share = _share(seconds, curr_total)
        prev_share = _share(previous["genres"].get(name, 0), prev_total)
        top_genres.append(
            {
                "name": name,
                "seconds": int(seconds),
                "share": _round_share(share),
                "delta_share": _round_share(share - prev_share),
            }
        )

    top_artists = [
        {
            "artist_id": artist["artist_id"],
            "name": artist["name"],
            "cover_art": artist["artist_id"],
            "plays": int(artist["plays"]),
            "seconds": int(artist["seconds"]),
        }
        for artist in sorted(
            current["artists"].values(),
            key=lambda item: (-item["seconds"], -item["plays"], item["name"]),
        )[:TOP_LIMIT]
    ]
    top_tracks = [
        {
            "track_id": track["track_id"],
            "title": track["title"],
            "artist": track["artist"],
            "artist_id": track["artist_id"],
            "cover_art": track["track_id"],
            "duration": int(track["duration"] or 0),
            "plays": int(track["plays"]),
            "seconds": int(track["seconds"]),
        }
        for track in sorted(
            current["tracks"].values(),
            key=lambda item: (-item["seconds"], -item["plays"], item["title"]),
        )[:TOP_LIMIT]
    ]

    # Активность: для недели/месяца — дни, для года — месяцы; нули заполняем,
    # чтобы пропуск дня не читался как дыра в данных.
    if key == "year":
        granularity = "month"
        points = []
        month = start.replace(day=1)
        while month <= end:
            mkey = month.strftime("%Y-%m")
            points.append({"key": mkey, "seconds": int(current["days"].get(mkey, 0))})
            if month.month == 12:
                month = month.replace(year=month.year + 1, month=1, day=1)
            else:
                month = month.replace(month=month.month + 1, day=1)
        # Для года bucket["days"] хранит дни, пересобираем месячную сумму.
        for point in points:
            point["seconds"] = sum(
                int(seconds)
                for day, seconds in current["days"].items()
                if day.startswith(point["key"])
            )
    else:
        granularity = "day"
        points = []
        cursor = start
        while cursor <= end:
            dkey = cursor.isoformat()
            points.append({"key": dkey, "seconds": int(current["days"].get(dkey, 0))})
            cursor += dt.timedelta(days=1)

    has_previous = prev_total > 0 or previous["plays"] > 0
    genre_changes: list[dict[str, Any]] = []
    new_artists: list[dict[str, Any]] = []
    if has_previous:
        names = set(current["genres"]) | set(previous["genres"])
        deltas = []
        for name in names:
            cur_share = _share(current["genres"].get(name, 0), curr_total)
            old_share = _share(previous["genres"].get(name, 0), prev_total)
            deltas.append((name, cur_share, old_share, cur_share - old_share))
        deltas.sort(key=lambda item: (-abs(item[3]), item[0]))
        genre_changes = [
            {
                "name": name,
                "share": _round_share(cur_share),
                "previous_share": _round_share(old_share),
                "delta_share": _round_share(delta),
            }
            for name, cur_share, old_share, delta in deltas[:GENRE_LIMIT]
        ]

        prev_top_artists = sorted(
            previous["artists"].values(),
            key=lambda item: (-item["seconds"], -item["plays"], item["name"]),
        )[:TOP_LIMIT]
        prev_keys = {
            (item["artist_id"] or item["name"]) for item in prev_top_artists
        }
        for artist in top_artists:
            akey = artist["artist_id"] or artist["name"]
            if akey in prev_keys:
                continue
            new_artists.append(artist)
            if len(new_artists) >= GENRE_LIMIT:
                break

    return {
        "status": "ok",
        "period": key,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "previous_from": prev_start.isoformat(),
        "previous_to": prev_end.isoformat(),
        "has_previous": has_previous,
        "summary": {
            "seconds": int(curr_total),
            "minutes": round(curr_total / 60, 1),
            "plays": int(current["plays"]),
            "unique_tracks": len(current["unique_track_ids"]),
            "unique_artists": len(current["unique_artist_keys"]),
        },
        "top_genres": top_genres,
        "top_artists": top_artists,
        "top_tracks": top_tracks,
        "activity": {"granularity": granularity, "points": points},
        "changes": {"genres": genre_changes, "new_artists": new_artists},
    }


def backfill(conn: sqlite3.Connection, *, now: dt.datetime | None = None) -> int:
    """Best-effort история для v15: последние 30 дней из `listens`, до 180 из `plays`.

    `listens` — пакеты по 30 секунд, поэтому группируем их в сессии трека:
    смена трека, `completed=1` или пауза >5 минут закрывает сессию. Сессия
    засчитывается, если набрала ≥30 секунд. `plays` берём только старше окна
    `listens` (30 дней), чтобы не посчитать один трек дважды. Флаг в `meta`
    делает повторный запуск идемпотентным.
    """
    if _meta_get(conn, _BACKFILL_KEY):
        return 0
    moment = _utc(now)
    recent_start = _stamp(moment - dt.timedelta(days=30))
    old_start = _stamp(moment - dt.timedelta(days=180))
    added = 0

    durations: dict[str, int] = {}

    def remember_duration(track_id: str, seconds_fallback: int) -> int:
        if track_id not in durations:
            durations.update(_duration_map(conn, [track_id]))
        value = durations.get(track_id) or 0
        return value if value > 0 else max(0, int(seconds_fallback))

    # 1) listens за последние 30 дней → сессии
    listen_rows = []
    if _table_exists(conn, "listens"):
        listen_rows = conn.execute(
            "SELECT id, user_id, track_id, played_at, seconds, completed "
            "FROM listens "
            "WHERE track_id IS NOT NULL AND TRIM(track_id) != '' AND played_at >= ? "
            "ORDER BY user_id, played_at, id",
            (recent_start,),
        ).fetchall()

    current_user: str | None = None
    session: dict[str, Any] | None = None

    def flush_session() -> None:
        nonlocal added, session
        if session is None:
            return
        if int(session["seconds"]) >= MIN_PLAY_SECONDS:
            day = session["start"].astimezone(dt.timezone.utc) + dt.timedelta(
                hours=DAY_OFFSET_HOURS
            )
            day_key = day.date().isoformat()
            seconds = remember_duration(
                session["track_id"], int(round(session["seconds"]))
            )
            _add_daily(conn, session["user_id"], day_key, session["track_id"], 1, seconds)
            added += 1
        session = None

    for row in listen_rows:
        uid = str(row["user_id"])
        if uid != current_user:
            flush_session()
            current_user = uid
        ts = _parse_stamp(row["played_at"])
        if ts is None:
            continue
        tid = str(row["track_id"])
        gap = (ts - session["last"]).total_seconds() if session is not None else 0.0
        if session is not None and (
            session["track_id"] != tid
            or session["completed"]
            or gap > SESSION_GAP_SECONDS
            or session["user_id"] != uid
        ):
            flush_session()
        if session is None:
            session = {
                "user_id": uid,
                "track_id": tid,
                "start": ts,
                "last": ts,
                "seconds": 0,
                "completed": False,
            }
        try:
            session["seconds"] += max(0, int(row["seconds"] or 0))
        except (TypeError, ValueError):
            pass
        session["last"] = ts
        session["completed"] = bool(row["completed"])
    flush_session()

    # 2) старые завершённые plays (30–180 дней): по одному прослушиванию.
    if _table_exists(conn, "plays") and _table_exists(conn, "tracks"):
        play_rows = conn.execute(
            "SELECT user_id, track_id, played_at FROM plays "
            "WHERE completed = 1 AND played_at < ? AND played_at >= ?",
            (recent_start, old_start),
        ).fetchall()
        for row in play_rows:
            ts = _parse_stamp(row["played_at"])
            if ts is None:
                continue
            tid = str(row["track_id"])
            day_key = (ts + dt.timedelta(hours=DAY_OFFSET_HOURS)).date().isoformat()
            seconds = remember_duration(tid, 0)
            _add_daily(conn, str(row["user_id"]), day_key, tid, 1, seconds)
            added += 1

    _meta_set(conn, _BACKFILL_KEY, _stamp(moment))
    return added


__all__ = [
    "DAILY_KEEP_DAYS",
    "MIN_PLAY_SECONDS",
    "PERIODS",
    "UNKNOWN_GENRE",
    "backfill",
    "maybe_rollup",
    "period_bounds",
    "record_play",
    "rollup",
    "summary",
]
