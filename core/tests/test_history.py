"""Действия из журнала прослушиваний: скип, половина, дослушал.

Границы важны: 29 и 30 секунд — разные вещи, и перепутать их значит либо
выкидывать нормальные прослушивания из вкуса, либо кормить волну мусором.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from app.db import connect, init_db
from app.history import classify, likes_as_actions, read_actions

NOW = dt.datetime(2026, 12, 2, 12, 0, tzinfo=dt.timezone.utc)


def stamp(delta_hours: float = 0, delta_days: float = 0) -> str:
    moment = NOW - dt.timedelta(hours=delta_hours, days=delta_days)
    return moment.strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture()
def db(tmp_path) -> Path:
    path = tmp_path / "dmu.db"
    init_db(path)
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO users(id, username, role) VALUES('u_1', 'demer', 'owner')"
        )
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Band')")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_2', 'Other')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) VALUES('tr_1', 'ar_1', 'One', 200)"
        )
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) "
            "VALUES('tr_2', 'ar_2', 'Two', 120)"
        )
        conn.execute("INSERT INTO tracks(id, title, duration) VALUES('tr_orphan', 'NoArtist', 100)")
    return path


def add_listen(path: Path, track: str, seconds: int, completed: int, played_at: str) -> None:
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO listens(user_id, track_id, played_at, seconds, completed, source) "
            "VALUES('u_1', ?, ?, ?, ?, 'web')",
            (track, played_at, seconds, completed),
        )


def test_classify_boundaries():
    assert classify(0, 200, 0) == "skip"
    assert classify(29, 200, 0) == "skip"
    assert classify(30, 200, 0) == "half"
    assert classify(150, 200, 0) == "half"
    assert classify(179, 200, 0) == "half"
    assert classify(180, 200, 0) == "full"
    assert classify(30, 0, 0) == "half", "без длительности 30 секунд — уже не скип"
    assert classify(5, 0, 0) == "skip"


def test_completed_wins_over_seconds():
    """Телефон присылает `submission=true` без длительности — это «дослушал»."""
    assert classify(1, 200, 1) == "full"
    assert classify(0, 200, 1) == "full"


def test_read_actions_maps_kinds_and_age(db):
    add_listen(db, "tr_1", 200, 1, stamp(delta_hours=1))
    add_listen(db, "tr_2", 60, 0, stamp(delta_hours=12))
    add_listen(db, "tr_1", 5, 0, stamp(delta_hours=24))

    actions = read_actions(db, "u_1", now=NOW)

    assert [action["kind"] for action in actions] == ["full", "half", "skip"]
    # Артист приходит голым id: так его понимают и карточки Deezer, и профиль.
    assert [action["artist_id"] for action in actions] == ["1", "2", "1"]
    assert actions[0]["age_days"] == pytest.approx(1 / 24, rel=1e-6)
    assert actions[2]["age_days"] == pytest.approx(1.0, rel=1e-6)


def test_rows_older_than_the_window_are_ignored(db):
    add_listen(db, "tr_1", 200, 1, stamp(delta_days=120))
    add_listen(db, "tr_2", 100, 0, stamp(delta_days=10))

    actions = read_actions(db, "u_1", now=NOW)

    assert [action["track_id"] for action in actions] == ["tr_2"]


def test_track_without_artist_is_not_an_action(db):
    add_listen(db, "tr_orphan", 100, 0, stamp())

    assert read_actions(db, "u_1", now=NOW) == []


def test_playlist_without_listens_is_empty(db):
    assert read_actions(db, "u_1", now=NOW) == []


def test_likes_are_actions_too(db):
    with connect(db) as conn:
        conn.execute("INSERT INTO likes(user_id, track_id, created_at) VALUES('u_1','tr_1',?)", (stamp(delta_days=3),))

    actions = likes_as_actions(db, "u_1", now=NOW)

    assert len(actions) == 1
    assert actions[0]["track_id"] == "tr_1"
    assert actions[0]["artist_id"] == "1"
    assert actions[0]["kind"] == "like"
    assert actions[0]["age_days"] == pytest.approx(3.0, rel=1e-6)
    assert actions[0]["seconds"] == 0


def test_broken_timestamp_does_not_crash(db):
    add_listen(db, "tr_1", 200, 1, "не дата")

    actions = read_actions(db, "u_1", now=NOW)

    assert len(actions) == 1
    assert actions[0]["age_days"] == 90.0
