"""Личная статистика: дневной агрегат, периоды, жанры, свёртка и бэкфилл."""

from __future__ import annotations

import datetime as dt
import json

import pytest

from app import stats, track_genres
from app.db import SCHEMA_VERSION, connect, init_db

NOW = dt.datetime(2026, 12, 22, 12, 0, 0, tzinfo=dt.timezone.utc)


def make_db(tmp_path):
    path = tmp_path / "stats.db"
    init_db(path)
    with connect(path) as conn:
        conn.execute("INSERT INTO users(id, username) VALUES('u1', 'tester')")
        conn.execute("INSERT INTO users(id, username) VALUES('u2', 'viewer')")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Alpha')")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_2', 'Beta')")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_3', 'Gamma')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_1', 'ar_1', 'First', 200)"
        )
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_2', 'ar_2', 'Second', 180)"
        )
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_3', NULL, 'Nothing', 120)"
        )
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_4', 'ar_3', 'Fresh', 300)"
        )
        conn.execute(
            "INSERT INTO track_genres(track_id, kind, name, source, weight, is_primary) "
            "VALUES('tr_1', 'leaf', 'Rock', 'deezer', 1.0, 1)"
        )
        conn.execute(
            "INSERT INTO artist_genres(artist_id, genres, source) VALUES("
            "'2', ?, 'deezer')",
            (
                json.dumps(
                    {"leaves": ["Pop"], "umbrellas": ["Pop"], "primary_leaf": "Pop"}
                ),
            ),
        )
        conn.execute(
            "INSERT INTO track_genres(track_id, kind, name, source, weight, is_primary) "
            "VALUES('tr_4', 'leaf', 'Pop', 'deezer', 1.0, 1)"
        )
    return path


def test_schema_v15_has_stats_tables(tmp_path):
    path = tmp_path / "schema.db"
    init_db(path)
    with connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"stats_daily", "stats_monthly"} <= tables


def test_period_bounds_week_month_year_and_previous():
    today = dt.date(2026, 12, 22)  # вторник

    week = stats.period_bounds("week", today)
    assert (week["start"], week["end"]) == (
        dt.date(2026, 12, 21),
        dt.date(2026, 12, 22),
    )
    assert (week["prev_start"], week["prev_end"]) == (
        dt.date(2026, 12, 14),
        dt.date(2026, 12, 15),
    )

    month = stats.period_bounds("month", today)
    assert (month["start"], month["end"]) == (
        dt.date(2026, 12, 1),
        dt.date(2026, 12, 22),
    )
    assert (month["prev_start"], month["prev_end"]) == (
        dt.date(2026, 11, 1),
        dt.date(2026, 11, 22),
    )

    year = stats.period_bounds("year", today)
    assert (year["start"], year["end"]) == (
        dt.date(2026, 1, 1),
        dt.date(2026, 12, 22),
    )
    assert (year["prev_start"], year["prev_end"]) == (
        dt.date(2025, 1, 1),
        dt.date(2025, 12, 22),
    )
    with pytest.raises(ValueError):
        stats.period_bounds("day", today)


def test_record_play_upserts_and_uses_msk_day(tmp_path):
    path = make_db(tmp_path)
    with connect(path) as conn:
        # 22 декабря 22:30 UTC — это уже 23 декабря по МСК (+3).
        moment = dt.datetime(2026, 12, 22, 22, 30, tzinfo=dt.timezone.utc)
        assert stats.record_play(conn, "u1", "tr_1", moment=moment) is True
        assert stats.record_play(conn, "u1", "tr_1", moment=moment) is True
        assert stats.record_play(conn, "u1", "tr_unknown", moment=moment, seconds_fallback=45) is True
        assert stats.record_play(conn, "u1", None, moment=moment) is False

        rows = conn.execute(
            "SELECT day, track_id, plays, seconds FROM stats_daily ORDER BY track_id"
        ).fetchall()
        assert [(r["day"], r["track_id"], r["plays"], r["seconds"]) for r in rows] == [
            ("2026-12-23", "tr_1", 2, 400),
            ("2026-12-23", "tr_unknown", 1, 45),
        ]


def test_summary_tops_genres_activity_and_changes(tmp_path):
    path = make_db(tmp_path)
    with connect(path) as conn:
        # Текущий месяц: tr_1 Rock, tr_2 Pop (artist fallback), tr_3 без жанра,
        # tr_4 Pop (новый артист Gamma).
        stats.record_play(conn, "u1", "tr_1", moment=dt.datetime(2026, 12, 10, tzinfo=dt.timezone.utc))
        stats.record_play(conn, "u1", "tr_1", moment=dt.datetime(2026, 12, 11, tzinfo=dt.timezone.utc))
        stats.record_play(conn, "u1", "tr_2", moment=dt.datetime(2026, 12, 11, tzinfo=dt.timezone.utc))
        stats.record_play(conn, "u1", "tr_3", moment=dt.datetime(2026, 12, 12, tzinfo=dt.timezone.utc))
        stats.record_play(conn, "u1", "tr_4", moment=dt.datetime(2026, 12, 12, tzinfo=dt.timezone.utc))
        # Прошлый отрезок: другом пользователю — не должно протечь.
        stats.record_play(conn, "u2", "tr_1", moment=dt.datetime(2026, 12, 10, tzinfo=dt.timezone.utc))
        # Прошлый период: Rock был реже, Pop — чаще.
        stats.record_play(conn, "u1", "tr_1", moment=dt.datetime(2026, 11, 5, tzinfo=dt.timezone.utc))
        stats.record_play(conn, "u1", "tr_2", moment=dt.datetime(2026, 11, 6, tzinfo=dt.timezone.utc))
        stats.record_play(conn, "u1", "tr_2", moment=dt.datetime(2026, 11, 7, tzinfo=dt.timezone.utc))

        body = stats.summary(conn, "u1", "month", now=NOW)

    assert body["status"] == "ok"
    assert body["period"] == "month"
    assert body["summary"] == {
        "seconds": 1000,
        "minutes": 16.7,
        "plays": 5,
        "unique_tracks": 4,
        "unique_artists": 3,
    }
    assert body["top_genres"][0]["name"] == "Pop"
    assert body["top_genres"][0]["share"] == 0.48
    assert body["top_genres"][0]["delta_share"] < 0
    assert {g["name"] for g in body["top_genres"]} == {"Rock", "Pop", "Без жанра"}
    assert body["top_tracks"][0]["track_id"] == "tr_1"
    assert body["top_tracks"][0]["cover_art"] == "tr_1"
    assert body["top_artists"][0]["artist_id"] == "ar_1"
    assert body["top_artists"][0]["cover_art"] == "ar_1"
    assert body["has_previous"] is True
    assert any(a["artist_id"] == "ar_3" for a in body["changes"]["new_artists"])
    assert body["changes"]["genres"]
    assert body["activity"]["granularity"] == "day"
    assert len(body["activity"]["points"]) == 22
    assert body["activity"]["points"][9]["key"] == "2026-12-10"
    assert body["activity"]["points"][9]["seconds"] == 200


def test_summary_empty_and_year_months(tmp_path):
    path = make_db(tmp_path)
    with connect(path) as conn:
        empty = stats.summary(conn, "u1", "month", now=NOW)
        assert empty["summary"]["seconds"] == 0
        assert empty["top_genres"] == []
        assert empty["top_tracks"] == []
        assert empty["has_previous"] is False
        assert empty["changes"] == {"genres": [], "new_artists": []}

        stats.record_play(conn, "u1", "tr_1", moment=dt.datetime(2026, 11, 5, tzinfo=dt.timezone.utc))
        year = stats.summary(conn, "u1", "year", now=NOW)
        assert year["activity"]["granularity"] == "month"
        assert len(year["activity"]["points"]) == 12
        assert year["activity"]["points"][10] == {"key": "2026-11", "seconds": 200}


def test_rollup_moves_old_days_and_is_idempotent(tmp_path):
    path = make_db(tmp_path)
    with connect(path) as conn:
        old_day = (NOW.date() - dt.timedelta(days=stats.DAILY_KEEP_DAYS + 1)).isoformat()
        kept_day = (NOW.date() - dt.timedelta(days=stats.DAILY_KEEP_DAYS)).isoformat()
        conn.execute(
            "INSERT INTO stats_daily(user_id, day, track_id, plays, seconds) "
            "VALUES('u1', ?, 'tr_1', 2, 400)",
            (old_day,),
        )
        conn.execute(
            "INSERT INTO stats_daily(user_id, day, track_id, plays, seconds) "
            "VALUES('u1', ?, 'tr_2', 1, 180)",
            (kept_day,),
        )

        moved = stats.rollup(conn, now=NOW)
        assert moved == 1
        assert conn.execute("SELECT COUNT(*) FROM stats_daily").fetchone()[0] == 1
        row = conn.execute(
            "SELECT month, plays, seconds FROM stats_monthly WHERE user_id = 'u1'"
        ).fetchone()
        assert (row["month"], row["plays"], row["seconds"]) == (old_day[:7], 2, 400)

        assert stats.rollup(conn, now=NOW) == 0
        assert conn.execute("SELECT plays FROM stats_monthly").fetchone()["plays"] == 2
        assert stats.maybe_rollup(conn, now=NOW) == 0


def test_effective_primary_genres_prefers_own_then_artist_fallback(tmp_path):
    path = make_db(tmp_path)
    with connect(path) as conn:
        result = track_genres.effective_primary_genres(
            conn, ["tr_1", "tr_2", "tr_3", "missing"]
        )
    assert result == {"tr_1": "Rock", "tr_2": "Pop"}


def test_backfill_counts_listens_sessions_and_old_completed_plays(tmp_path):
    path = make_db(tmp_path)
    with connect(path) as conn:
        # Свежая сессия tr_1: два пакета по 20 с = 40 с → одно прослушивание.
        conn.execute(
            "INSERT INTO listens(user_id, track_id, played_at, seconds, source) "
            "VALUES('u1', 'tr_1', '2026-12-10 10:00:00', 20, 'app')"
        )
        conn.execute(
            "INSERT INTO listens(user_id, track_id, played_at, seconds, source) "
            "VALUES('u1', 'tr_1', '2026-12-10 10:00:20', 20, 'app')"
        )
        # Скип tr_2: 10 с — не засчитывается.
        conn.execute(
            "INSERT INTO listens(user_id, track_id, played_at, seconds, source) "
            "VALUES('u1', 'tr_2', '2026-12-10 10:04:00', 10, 'app')"
        )
        # Старый completed play вне окна listens → учитывается один раз.
        conn.execute(
            "INSERT INTO plays(user_id, track_id, played_at, completed) "
            "VALUES('u1', 'tr_2', '2026-10-01 08:00:00', 1)"
        )
        # Свежий completed play дублирует listens → не считается.
        conn.execute(
            "INSERT INTO plays(user_id, track_id, played_at, completed) "
            "VALUES('u1', 'tr_1', '2026-12-10 10:00:00', 1)"
        )

        added = stats.backfill(conn, now=NOW)
        assert added == 2
        rows = conn.execute(
            "SELECT day, track_id, plays, seconds FROM stats_daily ORDER BY track_id"
        ).fetchall()
        assert [(r["day"], r["track_id"], r["plays"], r["seconds"]) for r in rows] == [
            ("2026-12-10", "tr_1", 1, 200),
            ("2026-10-01", "tr_2", 1, 180),
        ]

        assert stats.backfill(conn, now=NOW) == 0
        assert conn.execute("SELECT COUNT(*) FROM stats_daily").fetchone()[0] == 2


def test_migration_v14_to_v15_creates_tables_and_backfills(tmp_path):
    path = tmp_path / "dmu_v14.db"
    init_db(path)
    with connect(path) as conn:
        conn.execute("DROP TABLE stats_monthly")
        conn.execute("DROP TABLE stats_daily")
        conn.execute("PRAGMA user_version = 14")
        conn.execute("INSERT INTO users(id, username) VALUES('u1', 'tester')")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Alpha')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_1', 'ar_1', 'First', 200)"
        )
        conn.execute(
            "INSERT INTO listens(user_id, track_id, played_at, seconds, source) "
            "VALUES('u1', 'tr_1', datetime('now', '-1 day'), 45, 'app')"
        )

    init_db(path)

    with connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        row = conn.execute(
            "SELECT plays, seconds FROM stats_daily WHERE user_id = 'u1' AND track_id = 'tr_1'"
        ).fetchone()
        assert (row["plays"], row["seconds"]) == (1, 200)
        assert conn.execute(
            "SELECT value FROM meta WHERE key = 'stats_backfill_v1'"
        ).fetchone() is not None
