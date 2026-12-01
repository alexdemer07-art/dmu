"""Импорт лайков Яндекс.Музыки в Dmu: текст «Артист - Название» → лайки.

Запуск на сервере, из каталога приложения:

    cd /home/demer/dmu && .venv/bin/python /home/demer/import_yandex_likes.py \\
        --file /home/demer/yandex_likes.txt --user demer

Скрипт находит каждый трек в Deezer, заводит его в каталог и ставит лайк
(`INSERT OR IGNORE`). Заданий на скачивание НЕ создаёт: в v2 файлы качает сам
клиент по лайку, а тут важно только отметить любимое.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

# Скрипт лежит вне пакета приложения: добавляем рабочий каталог (dmu) в путь.
sys.path.insert(0, os.getcwd())

from app import catalog, importer  # noqa: E402
from app.db import connect  # noqa: E402
from app.tracks import TrackCard, ensure_track  # noqa: E402


async def resolve_line(db_path: Path, line, per_line: int = 5) -> dict | None:
    """Один запрос в Deezer по «Исполнитель Название» → лучший трек или None."""
    query = f"{line.artist} {line.title}".strip()
    found = await catalog.deezer("/search", {"q": query, "limit": per_line}, db_path)
    items = [catalog.track_item(x) for x in (found.get("data") or [])]
    best: dict | None = None
    best_score = -1
    for item in items:
        score = importer._score(item, line)
        if score > best_score:
            best, best_score = item, score
    return best


async def run(args) -> None:
    raw = Path(args.file).read_text(encoding="utf-8").replace("\r", "")
    parsed = importer.parse_text(raw)
    print(f"lines={len(parsed)}", flush=True)

    db_path = Path(args.db)
    with connect(db_path) as conn:
        row = conn.execute("SELECT id FROM users WHERE username = ?", (args.user,)).fetchone()
    if row is None:
        print(f"no_user={args.user!r}")
        return
    user_id = row["id"]

    matched: list[dict] = []
    for index, line in enumerate(parsed, 1):
        try:
            best = await resolve_line(db_path, line)
        except Exception as exc:  # noqa: BLE001 — один промах не должен ронять импорт
            print(f"miss line={index} error={type(exc).__name__}", flush=True)
            best = None
        if best:
            matched.append(best)
        if index % 25 == 0:
            print(f"resolved {index}/{len(parsed)} matched={len(matched)}", flush=True)
        # Deezer: ~10 запросов/с. Держимся заметно ниже лимита.
        await asyncio.sleep(0.12)

    print(f"matched={len(matched)}", flush=True)

    added = 0
    with connect(db_path) as conn:
        before = conn.execute(
            "SELECT COUNT(*) AS n FROM likes WHERE user_id = ?", (user_id,)
        ).fetchone()["n"]
        for track in matched:
            title = (track.get("title") or "").strip()
            raw_id = track.get("id")
            if not title or not raw_id:
                continue
            card = TrackCard(
                id=str(raw_id),
                title=title,
                artist=track.get("artist"),
                artist_id=track.get("artist_id"),
                album=track.get("album"),
                album_id=track.get("album_id"),
                duration=track.get("duration"),
                explicit=bool(track.get("explicit")),
                cover=track.get("cover"),
                preview=track.get("preview"),
                source=track.get("source") or "deezer",
            )
            track_id = ensure_track(conn, card)
            added += conn.execute(
                "INSERT OR IGNORE INTO likes(user_id, track_id) VALUES(?, ?)",
                (user_id, track_id),
            ).rowcount
        after = conn.execute(
            "SELECT COUNT(*) AS n FROM likes WHERE user_id = ?", (user_id,)
        ).fetchone()["n"]

    print(f"added={added} likes_before={before} likes_after={after}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", required=True)
    parser.add_argument("--user", default="demer")
    parser.add_argument("--db", default="data/dmu.db")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
