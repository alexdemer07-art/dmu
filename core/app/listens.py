"""Журнал прослушиваний: сколько человек действительно проиграл.

Отдельно от `plays`, потому что задачи разные. `plays` — «что играло», топливо
для волны: там важна пара (пользователь, трек) и окно 30/14 дней, а `seconds`
у старых строк пустой. Здесь — «сколько времени», и без честного времени
дашборд врёт на паузах, перемотках и офлайновых копиях.

Замер приходит с двух дверей:

- веб присылает пакеты накопленного медиавремени (`POST /api/listens`);
- Subsonic не передаёт длительность, поэтому на `submission=true` считаем
  трек прослушанным целиком — верхняя оценка, честно названная в дизайне.

Ретеншен — 30 дней: дашборд всё равно режет по этому окну, а журнал не растёт.
Чистка идёт и на старте сервиса, и при каждой записи (DELETE по индексу
дешевле, чем таймер в процессе; скрытого состояния нет — тесты детерминированы).
"""

from __future__ import annotations

import datetime as dt
import sqlite3

# Источники замера. Белый список, а не free text: иначе в группировке появятся
# «web», «Web» и «веб» как три разных способа слушать.
SOURCE_WEB = "web"
SOURCE_PHONE = "phone"
# Нативные приложения (Android/десктоп) присылают точные секунды сами, а не
# через пару скроблов: отдельная метка, чтобы не смешивать с оценкой Subsonic.
SOURCE_APP = "app"
SOURCES = (SOURCE_WEB, SOURCE_PHONE, SOURCE_APP)

KEEP_DAYS = 30
# Потолок одного замера — час. Больше присылает только сломанный или
# злонамеренный клиент: настоящий пакет — 30-60 секунд, фоновая вкладка после
# долгой спячки — минуты. Раньше потолок был сутки, и один вошедший мог
# нарисовать себе любой график.
MAX_SECONDS = 3600

# Дашборд показывает дни и часы по Москве: все пользователи сервиса живут в одной
# зоне, а UTC-«сегодня» уезжало бы на три часа и путало «сегодня слушал или вчера».
DAY_OFFSET_HOURS = 3
DAY_OFFSET = f"{DAY_OFFSET_HOURS:+d} hours"

UNKNOWN_DEVICE = "неизвестно"

_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def _stamp(moment: dt.datetime | None = None) -> str:
    """UTC-время в том же формате, что пишет SQLite (`datetime('now')`)."""
    moment = moment or dt.datetime.now(dt.timezone.utc)
    if moment.tzinfo is not None:
        moment = moment.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return moment.strftime(_TIME_FORMAT)


def device_label(user_agent: str | None) -> str:
    """Короткая метка устройства из User-Agent.

    Нужна, чтобы в дашборде было «Android» / «Windows», а не простыня UA.
    Порядок проверок важен: Android содержит «Linux», а iPad — «Mac OS X».
    Неизвестное не выдумываем: честное «неизвестно» лучше ложного «PC».
    """
    ua = (user_agent or "").strip()
    if not ua:
        return UNKNOWN_DEVICE
    lowered = ua.lower()
    if "android" in lowered:
        return "Android"
    if "iphone" in lowered or "ipad" in lowered or "ipod" in lowered:
        return "iOS"
    if "windows" in lowered:
        return "Windows"
    if "macintosh" in lowered or "mac os x" in lowered:
        return "Mac"
    if "linux" in lowered:
        return "Linux"
    return "другое"


def record(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    seconds: int,
    source: str = SOURCE_WEB,
    track_id: str | None = None,
    completed: bool = False,
    device: str | None = None,
    now: dt.datetime | None = None,
) -> bool:
    """Пишет замер. Возвращает False, если строка отброшена как мусор.

    Мусор не бросает исключение: замер приходит из браузера, а падение роута
    из-за кривого пакета сломало бы плееру отправку остальных.
    """
    try:
        value = int(seconds)
    except (TypeError, ValueError):
        return False
    if value <= 0 or value > MAX_SECONDS or source not in SOURCES:
        return False
    conn.execute(
        "INSERT INTO listens(user_id, track_id, played_at, seconds, completed, source, device) "
        "VALUES(?, ?, ?, ?, ?, ?, ?)",
        (
            user_id,
            track_id or None,
            _stamp(now),
            value,
            1 if completed else 0,
            source,
            device or UNKNOWN_DEVICE,
        ),
    )
    prune(conn, now=now)
    return True


def prune(
    conn: sqlite3.Connection, *, keep_days: int = KEEP_DAYS, now: dt.datetime | None = None
) -> int:
    """Удаляет замеры старше окна. Строка ровно на границе остаётся.

    `played_at < now - 30 дней` (строгое «меньше»): замер, сделанный ровно
    30 дней назад, ещё принадлежит окну и не должен исчезать из отчёта.
    """
    cursor = conn.execute(
        "DELETE FROM listens WHERE played_at < datetime(?, ?)",
        (_stamp(now), f"-{max(1, int(keep_days))} days"),
    )
    return cursor.rowcount


def _rows(conn: sqlite3.Connection, query: str, params: tuple = ()) -> list[sqlite3.Row]:
    return list(conn.execute(query, params))


def _minutes(seconds: int | None) -> float:
    """Секунды в минуты для отчёта: одна цифра после точки, без «0.0». """
    return round((seconds or 0) / 60, 1)


def summary(
    conn: sqlite3.Connection, *, now: dt.datetime | None = None, days: int = KEEP_DAYS
) -> dict:
    """Всё, что рисует страница дашборда, одним снимком.

    Источник истины — таблицы `listens`, `users`, `sessions`, `likes`. Считаем
    на чтении: 30 дней одного человека — это тысячи строк, а не миллионы,
    индексы по `(user_id, played_at)` и `(played_at)` держат это дёшево.
    """
    days = max(1, min(int(days), KEEP_DAYS))
    stamp = _stamp(now)
    # Считаем полные календарные дни по Москве, как и точки на графике.
    today = conn.execute(
        "SELECT date(datetime(?, ?)) AS day", (stamp, DAY_OFFSET)
    ).fetchone()["day"]
    midnight = dt.datetime.fromisoformat(today) - dt.timedelta(hours=DAY_OFFSET_HOURS)
    start = _stamp(midnight - dt.timedelta(days=days - 1))
    week = _stamp(midnight - dt.timedelta(days=6))

    totals = conn.execute(
        "SELECT COALESCE(SUM(seconds), 0) AS d30, "
        " COALESCE(SUM(CASE WHEN played_at >= ? THEN seconds END), 0) AS d7, "
        " COALESCE(SUM(CASE WHEN played_at >= ? THEN seconds END), 0) AS today, "
        " COUNT(*) AS listens FROM listens WHERE played_at >= ?",
        (week, _stamp(midnight), start),
    ).fetchone()

    people = conn.execute("SELECT COUNT(*) FROM users WHERE disabled_at IS NULL").fetchone()[0]
    online = _rows(
        conn,
        "SELECT u.username, MAX(s.last_seen) AS last_seen FROM sessions s "
        "JOIN users u ON u.id = s.user_id "
        "WHERE u.disabled_at IS NULL AND (s.expires_at IS NULL OR s.expires_at > ?) "
        "AND s.last_seen >= datetime(?, '-5 minutes') GROUP BY u.id ORDER BY last_seen DESC",
        (stamp, stamp),
    )
    online_names = {row["username"] for row in online}
    logins = conn.execute(
        "SELECT COUNT(DISTINCT user_id) FROM sessions WHERE created_at >= datetime(?, '-1 day')",
        (stamp,),
    ).fetchone()[0]

    users = _rows(
        conn,
        "SELECT u.id, u.username, u.role, u.disabled_at, "
        " NULLIF(MAX(COALESCE(u.last_login_at, ''), COALESCE(("
        "   SELECT MAX(s.created_at) FROM sessions s WHERE s.user_id = u.id"
        " ), '')), '') AS last_login_at, "
        " MAX(l.played_at) AS last_listen, "
        " COALESCE(SUM(CASE WHEN date(datetime(l.played_at, ?)) = ? THEN l.seconds END), 0) AS today, "
        " COALESCE(SUM(CASE WHEN l.played_at >= ? THEN l.seconds END), 0) AS d7, "
        " COALESCE(SUM(l.seconds), 0) AS d30, "
        " COUNT(l.id) AS listens, "
        " (SELECT COUNT(*) FROM likes k WHERE k.user_id = u.id) AS likes, "
        " (SELECT COUNT(*) FROM sessions s WHERE s.user_id = u.id "
        "    AND (s.expires_at IS NULL OR s.expires_at > ?)) AS sessions "
        "FROM users u LEFT JOIN listens l "
        "  ON l.user_id = u.id AND l.played_at >= ? "
        "GROUP BY u.id ORDER BY d30 DESC, u.username",
        (DAY_OFFSET, today, week, stamp, start),
    )

    per_day = {
        row["day"]: row["seconds"]
        for row in _rows(
            conn,
            "SELECT date(datetime(played_at, ?)) AS day, SUM(seconds) AS seconds "
            "FROM listens WHERE played_at >= ? GROUP BY day",
            (DAY_OFFSET, start),
        )
    }
    per_hour = {
        int(row["hour"]): row["seconds"]
        for row in _rows(
            conn,
            "SELECT strftime('%H', datetime(played_at, ?)) AS hour, SUM(seconds) AS seconds "
            "FROM listens WHERE played_at >= ? GROUP BY hour",
            (DAY_OFFSET, start),
        )
    }

    top_artists = _rows(
        conn,
        "SELECT COALESCE(ar.name, 'без артиста') AS artist, "
        " SUM(l.seconds) AS seconds, COUNT(l.id) AS listens "
        "FROM listens l LEFT JOIN tracks t ON t.id = l.track_id "
        "LEFT JOIN artists ar ON ar.id = t.artist_id "
        "WHERE l.played_at >= ? AND l.track_id IS NOT NULL "
        "GROUP BY ar.id ORDER BY seconds DESC LIMIT 10",
        (start,),
    )
    top_tracks = _rows(
        conn,
        "SELECT COALESCE(t.title, 'неизвестный трек') AS title, "
        " COALESCE(ar.name, '') AS artist, SUM(l.seconds) AS seconds, COUNT(l.id) AS listens "
        "FROM listens l LEFT JOIN tracks t ON t.id = l.track_id "
        "LEFT JOIN artists ar ON ar.id = t.artist_id "
        "WHERE l.played_at >= ? AND l.track_id IS NOT NULL "
        "GROUP BY l.track_id ORDER BY seconds DESC LIMIT 10",
        (start,),
    )

    per_source = {
        row["source"]: {"seconds": row["seconds"], "listens": row["listens"]}
        for row in _rows(
            conn,
            "SELECT source, SUM(seconds) AS seconds, COUNT(*) AS listens "
            "FROM listens WHERE played_at >= ? GROUP BY source",
            (start,),
        )
    }
    devices = _rows(
        conn,
        "SELECT COALESCE(NULLIF(device, ''), ?) AS device, SUM(seconds) AS seconds, "
        " COUNT(*) AS listens FROM listens WHERE played_at >= ? "
        "GROUP BY device ORDER BY seconds DESC",
        (UNKNOWN_DEVICE, start),
    )

    # Дни заводим все, включая пустые: пропуск дня в графике читается как
    # «данные потерялись», а не «ничего не слушал».
    day_list = []
    base = dt.date.fromisoformat(today)
    for shift in range(days - 1, -1, -1):
        day = (base - dt.timedelta(days=shift)).isoformat()
        day_list.append({"date": day, "seconds": per_day.get(day, 0)})

    return {
        "generated_at": stamp,
        "window_days": days,
        "day_offset_hours": DAY_OFFSET_HOURS,
        "totals": {
            "seconds_today": totals["today"] or 0,
            "seconds_7": totals["d7"] or 0,
            "seconds_30": totals["d30"] or 0,
            "listens_30": totals["listens"] or 0,
        },
        "now": {
            "people": people,
            "logins_24h": logins,
            "online_count": len(online),
            "online": [
                {"username": row["username"], "last_seen": row["last_seen"]} for row in online
            ],
        },
        "users": [
            {
                "username": row["username"],
                "role": row["role"],
                "last_login": row["last_login_at"],
                "last_listen": row["last_listen"],
                "minutes_today": _minutes(row["today"]),
                "minutes_7": _minutes(row["d7"]),
                "minutes_30": _minutes(row["d30"]),
                "listens_30": row["listens"],
                "likes": row["likes"],
                "id": row["id"],
                "disabled": row["disabled_at"] is not None,
                "sessions": row["sessions"],
                "online": row["username"] in online_names,
            }
            for row in users
        ],
        "days": day_list,
        "hours": [
            {"hour": hour, "minutes": _minutes(per_hour.get(hour))} for hour in range(24)
        ],
        "top_artists": [
            {
                "artist": row["artist"],
                "minutes": _minutes(row["seconds"]),
                "listens": row["listens"],
            }
            for row in top_artists
        ],
        "top_tracks": [
            {
                "title": row["title"],
                "artist": row["artist"],
                "minutes": _minutes(row["seconds"]),
                "listens": row["listens"],
            }
            for row in top_tracks
        ],
        "sources": per_source,
        "devices": [
            {
                "device": row["device"],
                "minutes": _minutes(row["seconds"]),
                "listens": row["listens"],
            }
            for row in devices
        ],
    }
