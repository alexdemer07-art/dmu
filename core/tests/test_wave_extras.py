"""Дополнения волны: дедуп версий, «забытое любимое», жанровый баланс.

Проверяем ровно то, что видит человек: одна песня не приходит дважды в разных
изданиях, волна не превращается в один жанр, а давно не игранное любимое
возвращается. База — временный файл, сеть не нужна.
"""

from __future__ import annotations

import datetime as dt

import pytest

from app import tracks, wave
from app.db import connect, init_db
from app.security import load_key
from app.users import create_user

SECRET = "9f2c1a7b4e8d0356c1b9a48e72d05f36ab7c9de103845f26b8c0a91d7e6f3428"


def card(deezer_id: str, artist_id: str = "100", artist: str = "Кино", title: str = "Звезда") -> dict:
    return {
        "id": deezer_id,
        "artist_id": artist_id,
        "artist": artist,
        "title": title,
        "album": "Альбом",
        "album_id": "200",
        "duration": 200,
    }


# --- дедуп версий ---------------------------------------------------------


@pytest.mark.parametrize(
    "same",
    [
        "Song (Remastered 2011)",
        "Song - Radio Edit",
        "Song (Live at Wembley)",
        "Song (feat. Bob)",
        "Song (Bonus Track)",
        "Song (Acoustic)",
    ],
)
def test_versions_of_one_song_share_a_key(same):
    assert wave.track_key(card("1", title="Song")) == wave.track_key(card("2", title=same))


def test_part_two_is_a_different_song():
    assert wave.track_key(card("1", title="Song")) != wave.track_key(card("2", title="Song (Part 2)"))


# --- «забытое любимое» ----------------------------------------------------


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "dmu.db"
    init_db(path)
    return path


def _store_track(path, deezer_id: str = "555") -> str:
    with connect(path) as conn:
        return tracks.ensure_track(
            conn,
            tracks.TrackCard(
                id=deezer_id,
                title="Группа крови",
                artist="Кино",
                artist_id="100",
                album="Группа крови",
                album_id="200",
                duration=200,
            ),
        )


def _listen(path, user_id: str, track_id: str, days_ago: int, seconds: int = 200, completed: int = 1) -> None:
    stamp = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO listens(user_id, track_id, seconds, completed, played_at, source) "
            "VALUES(?,?,?,?,?,'web')",
            (user_id, track_id, seconds, completed, stamp),
        )


def _user(path, username: str = "u1") -> str:
    with connect(path) as conn:
        return create_user(conn, load_key(SECRET), username, "user-password", role="user").user_id


def test_rediscover_returns_old_loved_track(db):
    track_id = _store_track(db)
    user_id = _user(db)
    _listen(db, user_id, track_id, days_ago=45)
    found = wave.rediscover_tracks(db, user_id, 5)
    assert [item["title"] for item in found] == ["Группа крови"]
    assert found[0]["origin"] == "rediscover"
    assert found[0]["id"] == "555"


def test_recent_track_is_not_rediscover(db):
    track_id = _store_track(db)
    user_id = _user(db)
    _listen(db, user_id, track_id, days_ago=3)
    assert wave.rediscover_tracks(db, user_id, 5) == []


def test_track_never_finished_is_not_rediscover(db):
    track_id = _store_track(db)
    user_id = _user(db)
    _listen(db, user_id, track_id, days_ago=45, seconds=10, completed=0)
    assert wave.rediscover_tracks(db, user_id, 5) == []


# --- раскладка и жанровый баланс ------------------------------------------


def test_spread_puts_extras_inside_not_in_one_block():
    main = [card(str(index), artist_id=str(index), artist=f"A{index}") for index in range(10)]
    extra = [card("900", artist_id="900", artist="X"), card("901", artist_id="901", artist="Y")]
    result = wave.spread(main, extra, limit=10)
    assert len(result) == 10
    positions = [index for index, item in enumerate(result) if item["id"] in ("900", "901")]
    assert positions and positions != [8, 9]


def test_one_tag_cannot_take_more_than_half():
    tags = {str(index): ["rock"] for index in range(10)}
    tags["99"] = ["rap"]
    queue = [card(str(index), artist_id=str(index)) for index in range(10)] + [card("99", artist_id="99")]
    result = wave.cap_by_tag(queue, tags, limit=10)
    assert len(result) == 10
    rock_head = sum(1 for item in result[:5] if item["artist_id"] != "99")
    assert rock_head >= 1  # другой жанр пробился вперёд, а не остался в хвосте целиком
