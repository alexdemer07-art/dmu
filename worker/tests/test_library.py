"""Раскладка библиотеки, имена файлов и хеши."""

from __future__ import annotations

from pathlib import Path

from worker import library


def test_sanitize_removes_windows_forbidden_chars():
    assert library.sanitize('AC/DC: Back? "Live" <1991>') == "AC_DC_ Back_ _Live_ _1991_"


def test_sanitize_keeps_normal_names():
    assert library.sanitize("Сплин") == "Сплин"
    assert library.sanitize("  Daft Punk  ") == "Daft Punk"


def test_sanitize_handles_empty_and_dots():
    assert library.sanitize("   ") == "Unknown"
    assert library.sanitize("...") == "Unknown"
    assert library.sanitize("", fallback="Unknown Album") == "Unknown Album"


def test_sanitize_limits_length():
    long_name = "Ы" * 300
    assert len(library.sanitize(long_name)) == 80


def test_target_path_layout(tmp_path):
    path = library.target_path(tmp_path, "Сплин", "Гранатовый альбом", 3, "Романс")
    assert path == tmp_path / "Сплин" / "Гранатовый альбом" / "03 - Романс.mp3"


def test_target_path_without_track_number(tmp_path):
    path = library.target_path(tmp_path, "Сплин", "Альбом", None, "Романс")
    assert path.name == "Романс.mp3"


def test_target_path_compilation_goes_to_various_artists(tmp_path):
    path = library.target_path(tmp_path, "Разные", "Сборник", 1, "Трек", compilation=True)
    assert path.parts[-3] == library.COMPILATION


def test_target_path_falls_back_on_missing_metadata(tmp_path):
    path = library.target_path(tmp_path, None, None, None, "Без тегов")
    assert path == tmp_path / "Unknown Artist" / "Unknown Album" / "Без тегов.mp3"


def test_sha256_of_file(tmp_path):
    import hashlib

    file = tmp_path / "a.bin"
    file.write_bytes(b"dmu")
    assert library.file_sha256(file) == hashlib.sha256(b"dmu").hexdigest()
    assert len(library.file_sha256(file)) == 64
