"""Ретеншен журнала: 30 дней — окно дашборда, и граница ведёт себя предсказуемо.

Уровень 2: время здесь — единственное, что решает, живёт строка или нет,
поэтому «сейчас» подменяется явно, без sleep и без живых часов.
"""

from __future__ import annotations

import datetime as dt

from app import listens
from app.config import Settings
from app.db import connect
from app.main import create_app

NOW = dt.datetime(2026, 12, 1, 12, 0, 0, tzinfo=dt.timezone.utc)


def prepare(tmp_path, secret_key) -> Settings:
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret-pass",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    create_app(settings)
    return settings


def add_at(conn, user_id: str, days_ago: int) -> None:
    moment = NOW - dt.timedelta(days=days_ago)
    conn.execute(
        "INSERT INTO listens(user_id, track_id, played_at, seconds, source, device) "
        "VALUES(?, 'tr_1', ?, 60, 'web', 'Windows')",
        (user_id, moment.strftime("%Y-%m-%d %H:%M:%S")),
    )


def test_prune_keeps_window_and_drops_tail(tmp_path, secret_key):
    settings = prepare(tmp_path, secret_key)
    with connect(settings.db_path) as conn:
        user_id = conn.execute("SELECT id FROM users").fetchone()["id"]
        add_at(conn, user_id, 29)
        add_at(conn, user_id, 30)  # ровно на границе — ещё в окне
        add_at(conn, user_id, 31)

        removed = listens.prune(conn, now=NOW)
        left = [
            row["days"]
            for row in conn.execute(
                "SELECT ROUND(julianday(?) - julianday(played_at)) AS days FROM listens",
                (NOW.strftime("%Y-%m-%d %H:%M:%S"),),
            )
        ]

    assert removed == 1, "удалить нужно только 31-дневную строку"
    assert sorted(left) == [29, 30]


def test_record_prunes_old_rows_on_write(tmp_path, secret_key):
    """Между рестартами журнал не растёт: чистка едет вместе с записью."""
    settings = prepare(tmp_path, secret_key)
    with connect(settings.db_path) as conn:
        user_id = conn.execute("SELECT id FROM users").fetchone()["id"]
        add_at(conn, user_id, 40)

        assert listens.record(conn, user_id, seconds=30, now=NOW) is True

        count = conn.execute("SELECT COUNT(*) FROM listens").fetchone()[0]

    assert count == 1, "осталась только свежая запись"


def test_summary_ignores_rows_outside_window(tmp_path, secret_key):
    """Даже если чистка ещё не доехала, сводка не считает старше окна."""
    settings = prepare(tmp_path, secret_key)
    with connect(settings.db_path) as conn:
        user_id = conn.execute("SELECT id FROM users").fetchone()["id"]
        add_at(conn, user_id, 10)
        add_at(conn, user_id, 45)

        body = listens.summary(conn, now=NOW)

    assert body["totals"]["seconds_30"] == 60
    assert body["totals"]["listens_30"] == 1
    assert body["users"][0]["minutes_30"] == 1.0
