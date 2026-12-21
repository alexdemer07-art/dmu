"""Per-track жанры: evidence, приоритет источников, fallback и alias'ы."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import db, genres, track_genres
from app.db import connect, init_db


@pytest.fixture()
def db_path(tmp_path) -> Path:
    path = tmp_path / "dmu.db"
    init_db(path)
    return path


def test_evidence_from_meta_and_merge_primary_order():
    youtube = track_genres.evidence_from_meta(
        "youtube",
        {"tags": ["phonk", "official video"], "title": "Drift Phonk Mix"},
    )
    assert {(row["kind"], row["name"]) for row in youtube} == {
        ("leaf", "Phonk"),
        ("umbrella", "Hip-Hop & R&B"),
    }
    assert all(row["source"] == "youtube" and row["weight"] == 0.4 for row in youtube)

    deezer = track_genres.evidence_from_meta("deezer", {"genres": ["Rock"]})
    merged = track_genres.merge_evidence(youtube + deezer)
    leaves = [row for row in merged if row["kind"] == "leaf"]
    umbrellas = [row for row in merged if row["kind"] == "umbrella"]
    assert leaves[0]["name"] == "Phonk"
    assert leaves[0]["is_primary"] == 1
    # Deezer-зонтик тяжелее YouTube-зонтика, значит первичный — он.
    assert umbrellas[0]["name"] == "Rock & Alternative"
    assert umbrellas[0]["source"] == "deezer"
    assert umbrellas[0]["is_primary"] == 1
    assert any(row["name"] == "Hip-Hop & R&B" and not row["is_primary"] for row in umbrellas)


def test_evidence_rejects_unknown_source_and_bad_meta():
    with pytest.raises(ValueError):
        track_genres.evidence_from_meta("forum", {"tags": ["rock"]})
    with pytest.raises(ValueError):
        track_genres.evidence_from_meta("youtube", [])


def test_save_evidence_stores_raw_and_normalized(db_path):
    updated = track_genres.save_evidence(
        db_path,
        "tr_1",
        "youtube",
        {"id": "vid1", "tags": ["phonk", "official video", "2026"], "title": "Track"},
    )
    assert {row["name"] for row in updated} == {"Phonk", "Hip-Hop & R&B"}
    with connect(db_path) as conn:
        raw = conn.execute(
            "SELECT ref, payload FROM track_sources WHERE track_id = 'tr_1' "
            "AND provider = 'youtube'"
        ).fetchone()
    assert raw["ref"] == "vid1"
    assert json.loads(raw["payload"])["tags"] == ["phonk", "official video", "2026"]

    result = track_genres.genres_for_track(db_path, "tr_1")
    assert result == {
        "leaves": ["Phonk"],
        "umbrellas": ["Hip-Hop & R&B"],
        "primary_leaf": "Phonk",
        "primary_umbrella": "Hip-Hop & R&B",
        "sources": ["youtube"],
    }


def test_track_genres_override_artist_fallback(db_path):
    with connect(db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Band')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title) VALUES('tr_1', 'ar_1', 'Song')"
        )
        conn.execute(
            "INSERT INTO artist_genres(artist_id, genres, source) "
            "VALUES('1', ?, 'deezer')",
            (
                json.dumps(
                    {"leaves": ["Rock"], "umbrellas": ["Rock & Alternative"]}
                ),
            ),
        )

    fallback = track_genres.genres_for_track(db_path, "tr_1")
    assert fallback["leaves"] == ["Rock"]
    assert fallback["umbrellas"] == ["Rock & Alternative"]
    assert fallback["sources"] == ["artist"]

    track_genres.save_evidence(db_path, "tr_1", "deezer", {"genres": ["Electronic"]})
    own = track_genres.genres_for_track(db_path, "tr_1")
    assert own["umbrellas"] == ["Electronic"]
    assert own["sources"] == ["deezer"]
    assert "Rock" not in own["leaves"]


def test_multiple_sources_keep_all_leaves_and_one_primary(db_path):
    track_genres.save_evidence(db_path, "tr_1", "deezer", {"genres": ["Rock"]})
    track_genres.save_evidence(
        db_path,
        "tr_1",
        "youtube",
        {"tags": ["post punk", "punk", "unknown noise"], "title": "Song"},
    )
    result = track_genres.genres_for_track(db_path, "tr_1")
    assert set(result["leaves"]) == {"Post-Punk", "Pop Punk"}
    assert set(result["umbrellas"]) == {"Rock & Alternative"}
    assert result["primary_umbrella"] == "Rock & Alternative"
    assert result["primary_leaf"] in {"Post-Punk", "Pop Punk"}
    with connect(db_path) as conn:
        primary_leaves = conn.execute(
            "SELECT COUNT(*) FROM track_genres WHERE track_id = 'tr_1' "
            "AND kind = 'leaf' AND is_primary = 1"
        ).fetchone()[0]
    assert primary_leaves == 1


def test_tracks_with_tag_and_validation(db_path):
    track_genres.save_evidence(db_path, "tr_2", "youtube", {"tags": ["phonk"]})
    track_genres.save_evidence(db_path, "tr_1", "youtube", {"tags": ["phonk"]})
    assert track_genres.tracks_with_tag(db_path, "leaf", "Phonk") == ["tr_1", "tr_2"]
    assert track_genres.tracks_with_tag(db_path, "leaf", "Phonk", limit=1) == ["tr_1"]
    assert track_genres.tracks_with_tag(db_path, "leaf", "Phonk", limit=0) == []
    with pytest.raises(ValueError):
        track_genres.tracks_with_tag(db_path, "genre", "Phonk")
    with pytest.raises(ValueError):
        track_genres.tracks_with_tag(db_path, "leaf", "Not A Genre")


def test_available_leaves_only_counts_tracks_in_catalog(db_path):
    with connect(db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Artist')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title) VALUES('tr_1', 'ar_1', 'Song')"
        )
    track_genres.save_evidence(db_path, "tr_1", "deezer", {"genres": ["Deep House"]})
    # Строки жанра для трека вне каталога не делают чип доступным.
    track_genres.save_evidence(db_path, "tr_404", "deezer", {"genres": ["Rock"]})

    assert track_genres.available_leaves(db_path) == {"Deep House"}
    assert track_genres.available_leaves(db_path, ["Deep House", "House"]) == {"Deep House"}
    assert track_genres.available_leaves(db_path, []) == set()
    assert track_genres.available_leaves(db_path, ["House"]) == set()


def test_renormalize_rebuilds_from_stored_raw_without_network(db_path):
    track_genres.save_evidence(db_path, "tr_1", "youtube", {"tags": ["unknown noise"]})
    assert track_genres.genres_for_track(db_path, "tr_1")["leaves"] == []

    with connect(db_path) as conn:
        conn.execute(
            "UPDATE track_sources SET payload = ? WHERE track_id = 'tr_1'",
            (json.dumps({"tags": ["deep house"]}),),
        )
    assert track_genres.renormalize(db_path) == 1
    result = track_genres.genres_for_track(db_path, "tr_1")
    assert result["leaves"] == ["Deep House"]
    assert result["umbrellas"] == ["Electronic"]


def test_alias_merge_moves_track_metadata_to_canonical(db_path):
    with connect(db_path) as conn:
        conn.execute("INSERT INTO users(id, username) VALUES('u1', 'user1')")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Artist')")
        conn.executemany(
            "INSERT INTO tracks(id, artist_id, title, duration, created_at) "
            "VALUES(?, 'ar_1', 'Song', 200, ?)",
            [("tr_a", "2026-01-01 00:00:00"), ("tr_b", "2026-01-02 00:00:00")],
        )
        conn.execute("INSERT INTO likes(user_id, track_id) VALUES('u1', 'tr_a')")
    track_genres.save_evidence(db_path, "tr_a", "youtube", {"tags": ["phonk"]})
    track_genres.save_evidence(db_path, "tr_b", "deezer", {"genres": ["Electronic"]})

    with connect(db_path) as conn:
        db._merge_duplicate_tracks(conn)
        aliases = {
            row["alias_id"]: row["track_id"]
            for row in conn.execute("SELECT alias_id, track_id FROM track_aliases")
        }
        assert aliases == {"tr_b": "tr_a"}
        assert conn.execute(
            "SELECT COUNT(*) FROM track_genres WHERE track_id = 'tr_b'"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM track_sources WHERE track_id = 'tr_b'"
        ).fetchone()[0] == 0

    canonical = track_genres.genres_for_track(db_path, aliases["tr_b"])
    assert set(canonical["leaves"]) == {"Phonk"}
    assert set(canonical["umbrellas"]) == {"Hip-Hop & R&B", "Electronic"}
    assert track_genres.genres_for_track(db_path, "tr_b") == canonical


def test_save_evidence_validates_inputs(db_path):
    with pytest.raises(ValueError):
        track_genres.save_evidence(db_path, "tr_1", "forum", {"tags": ["rock"]})
    with pytest.raises(ValueError):
        track_genres.save_evidence(db_path, "tr_1", "youtube", [])
    with pytest.raises(ValueError):
        track_genres.save_evidence(db_path, "", "youtube", {"tags": ["rock"]})
