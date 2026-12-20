"""Канонический резолвер карточек: та же песня не заводится второй строкой."""

from __future__ import annotations

import pytest

from app import matching, tracks
from app.db import connect, init_db


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "dmu.db"
    init_db(path)
    return path


def card(track_id: str = "72079871", **overrides) -> tracks.TrackCard:
    data = {
        "id": track_id,
        "title": "Три полоски",
        "artist": "Animal ДжаZ",
        "artist_id": "1",
        "album": "Альбом",
        "album_id": "10",
        "duration": 263,
        "preview": "https://p/1",
    }
    data.update(overrides)
    return tracks.TrackCard(**data)


def test_same_song_from_another_deezer_id_returns_canonical_without_insert(db):
    with connect(db) as conn:
        first = tracks.ensure_track(conn, card())
        second = tracks.ensure_track(
            conn,
            card(
                "1578279702",
                title="Три полоски (Remastered)",
                duration=231,
                album="Переиздание",
                album_id="20",
                preview="https://p/2",
            ),
        )
        radio = tracks.ensure_track(
            conn, card("429694692", title="Три полоски - Radio Edit", duration=263)
        )
        row_count = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
        key = conn.execute(
            "SELECT artist_key, title_key FROM track_keys WHERE track_id = ?", (first,)
        ).fetchone()
        previews = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]

    assert first == second == radio == "tr_72079871"
    assert row_count == 1
    assert tuple(key) == matching.track_key("Animal ДжаZ", "Три полоски")
    assert previews == 1, "чужое превью клону не добавляется"


def test_out_of_window_other_artist_and_remix_are_separate_tracks(db):
    with connect(db) as conn:
        base = tracks.ensure_track(conn, card())
        far = tracks.ensure_track(conn, card("999", duration=400))
        other = tracks.ensure_track(conn, card("1000", artist="Другой Артист"))
        remix = tracks.ensure_track(
            conn, card("1001", title="Три полоски (Krot Remix)", duration=263)
        )
        ids = {row[0] for row in conn.execute("SELECT id FROM tracks")}
        keys = {
            row["track_id"]: (row["artist_key"], row["title_key"])
            for row in conn.execute("SELECT track_id, artist_key, title_key FROM track_keys")
        }

    assert {base, far, other, remix} == {"tr_72079871", "tr_999", "tr_1000", "tr_1001"}
    assert ids == {base, far, other, remix}
    assert keys[base] == ("animal джаz", "три полоски")
    assert keys[far] == ("animal джаz", "три полоски")
    assert keys[other] == ("другой артист", "три полоски")
    assert keys[remix] == ("animal джаz", "три полоски krot remix")


def test_alias_resolves_to_canonical_and_old_card_does_not_insert(db):
    with connect(db) as conn:
        canonical = tracks.ensure_track(conn, card())
        conn.execute(
            "INSERT INTO track_aliases(alias_id, track_id) VALUES('tr_old', ?)", (canonical,)
        )
        assert tracks.resolve_track_id(conn, "tr_old") == canonical
        assert tracks.resolve_track_id(conn, canonical) == canonical
        assert tracks.resolve_track_id(conn, "tr_unknown") == "tr_unknown"

        old_card = tracks.ensure_track(conn, card("old"))
        count = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]

    assert old_card == canonical
    assert count == 1


def test_existing_track_key_is_updated_when_title_changes(db):
    with connect(db) as conn:
        first = tracks.ensure_track(
            conn, card("5", title="Song", artist="Artist", duration=200)
        )
        same = tracks.ensure_track(
            conn, card("5", title="New Song", artist="Artist", duration=200)
        )
        key = conn.execute(
            "SELECT artist_key, title_key FROM track_keys WHERE track_id = ?", (first,)
        ).fetchone()
        count = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]

    assert first == same == "tr_5"
    assert tuple(key) == ("artist", "new song")
    assert count == 1


def test_multiple_existing_matches_pick_canonical_by_links(db):
    with connect(db) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute("INSERT INTO users(id, username) VALUES('u1', 'user1')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration, created_at) "
            "VALUES('tr_low', 'ar_1', 'Выхода нет', 200, '2025-01-01 00:00:00')"
        )
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration, created_at) "
            "VALUES('tr_high', 'ar_1', 'Выхода нет', 205, '2026-01-01 00:00:00')"
        )
        conn.executemany(
            "INSERT INTO track_keys(track_id, artist_key, title_key) VALUES(?, ?, ?)",
            [
                ("tr_low", "сплин", "выхода нет"),
                ("tr_high", "сплин", "выхода нет"),
            ],
        )
        conn.execute("INSERT INTO likes(user_id, track_id) VALUES('u1', 'tr_high')")

        resolved = tracks.ensure_track(
            conn,
            card(
                "new",
                title="Выхода нет",
                artist="Сплин",
                duration=202,
                album="Гранатовый альбом",
            ),
        )
        ids = {row[0] for row in conn.execute("SELECT id FROM tracks")}

    assert resolved == "tr_high"
    assert ids == {"tr_low", "tr_high"}
