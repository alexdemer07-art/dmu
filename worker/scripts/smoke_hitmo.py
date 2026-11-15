"""Smoke HitMo: живой поиск и скачивание одного трека через настоящую сеть.

В pytest такое не ходит: там только разбор фикстур. Здесь проверяется связка
«httpx + разметка + отбор + скачивание» на живом сайте, поэтому запуск ручной:

    python -m worker.scripts.smoke_hitmo
    python -m worker.scripts.smoke_hitmo "Сплин" "Романс"
    python -m worker.scripts.smoke_hitmo "Ленинград" "Экспонат" --mirror https://ru.hitmox.net
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import tempfile
from pathlib import Path

from worker import hitmo, resolver

logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke HitMo: поиск и скачивание")
    parser.add_argument("artist", nargs="?", default="Сплин", help="исполнитель")
    parser.add_argument("title", nargs="?", default="Романс", help="название")
    parser.add_argument("--duration", type=int, default=None, help="ожидаемая длительность, с")
    parser.add_argument(
        "--mirror",
        action="append",
        default=None,
        help="зеркало (можно несколько); по умолчанию оба встроенных",
    )
    parser.add_argument("--keep", default=None, help="куда положить файл; по умолчанию временный")
    args = parser.parse_args()

    mirrors = tuple(args.mirror) if args.mirror else hitmo.DEFAULT_MIRRORS
    print("зеркала:", ", ".join(mirrors))
    print("порядок источников:", " -> ".join(resolver.source_order(args.artist, args.title)))

    tracks = hitmo.search(args.artist, args.title, mirrors=mirrors)
    print(f"выдача: {len(tracks)} треков")
    for item in tracks[:10]:
        print("  ", item.label())

    best = resolver.pick_hitmo_best(tracks, args.artist, args.title, args.duration)
    if best is None:
        print("не нашлось версии, которую не стыдно положить в библиотеку")
        return 1
    print(f"выбран: {best.uploader} — {best.title} | {best.url} | дата {best.date}")

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(args.keep) if args.keep else Path(tmp) / "hitmo-smoke.mp3"
        path, suffix, content_type = resolver.download_track(best, target)
        size = path.stat().st_size
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        print(f"скачано: {path} ({size} байт, {suffix}, {content_type})")
        print("sha256:", digest)
        if size < hitmo.MIN_AUDIO_BYTES:
            print("файл меньше ожидаемого: похоже на заглушку")
            return 1

    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
