"""Наполнить базу демо-данными, чтобы проверить контракт без настоящих файлов.

Запуск: ..\\.venv\\Scripts\\python.exe scripts\\seed_demo.py
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_settings  # noqa: E402
from app.db import connect, init_db  # noqa: E402
from app.users import bootstrap_user, owner_row  # noqa: E402


def sid(prefix: str, *parts: str) -> str:
    digest = hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]
    return f"{prefix}_{digest}"


def main() -> None:
    settings = load_settings()
    init_db(settings.db_path)
    # Лайк принадлежит пользователю, поэтому владелец должен существовать раньше.
    bootstrap_user(settings)

    artist_id = sid("ar", "Сплин")
    album_id = sid("al", "Сплин", "Гранатовый альбом")
    track_ids = [
        sid("tr", "Сплин", "Гранатовый альбом", str(n), title)
        for n, title in enumerate(["Весь этот бред", "Орбит без сахара", "Романс"], start=1)
    ]

    with connect(settings.db_path) as conn:
        owner = owner_row(conn)
        conn.execute(
            "INSERT OR REPLACE INTO artists(id, name) VALUES(?, ?)", (artist_id, "Сплин")
        )
        conn.execute(
            "INSERT OR REPLACE INTO albums(id, artist_id, name, year) VALUES(?, ?, ?, ?)",
            (album_id, artist_id, "Гранатовый альбом", 1998),
        )
        for position, (track_id, title) in enumerate(
            zip(track_ids, ["Весь этот бред", "Орбит без сахара", "Романс"]), start=1
        ):
            conn.execute(
                """
                INSERT OR REPLACE INTO tracks
                    (id, album_id, artist_id, title, track_no, disc_no, year,
                     duration, size, suffix, content_type, bitrate,
                     is_uncensored)
                VALUES(?, ?, ?, ?, ?, 1, 1998, 240, 9600000, 'mp3', 'audio/mpeg', 320, 1)
                """,
                (track_id, album_id, artist_id, title, position),
            )
        conn.execute(
            "INSERT OR IGNORE INTO likes(user_id, track_id) VALUES(?, ?)",
            (owner["id"], track_ids[0]),
        )

    print(f"seeded: artist={artist_id} album={album_id} tracks={len(track_ids)}")
    print(f"db: {settings.db_path}")


if __name__ == "__main__":
    main()
