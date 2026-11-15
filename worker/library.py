"""Раскладка библиотеки, теги и хеши.

Правила одни на весь проект: `<Artist>/<Album>/<NN> - <Title>.mp3`, сборники —
`Various Artists/<Album>/`. Имя файла должно быть валидным для Windows и не терять
информацию: заменяем только запрещённые символы, всё остальное оставляем.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
SPACES = re.compile(r"\s+")
MAX_PART = 80

COMPILATION = "Various Artists"


def sanitize(name: str, fallback: str = "Unknown") -> str:
    """Приводит кусок пути к безопасному для Windows виду."""
    cleaned = FORBIDDEN.sub("_", (name or "").strip())
    cleaned = SPACES.sub(" ", cleaned).strip(" .")
    if not cleaned:
        cleaned = fallback
    return cleaned[:MAX_PART].strip(" .")


def target_path(
    root: Path,
    artist: str | None,
    album: str | None,
    track_no: int | None,
    title: str,
    suffix: str = "mp3",
    compilation: bool = False,
) -> Path:
    artist_part = COMPILATION if compilation else sanitize(artist or "", "Unknown Artist")
    album_part = sanitize(album or "", "Unknown Album")
    title_part = sanitize(title or "", "Untitled")
    number = f"{track_no:02d} - " if track_no else ""
    return root / artist_part / album_part / f"{number}{title_part}.{suffix}"


def file_sha256(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def write_tags(
    path: Path,
    title: str,
    artist: str | None,
    album: str | None,
    track_no: int | None = None,
) -> None:
    """Пишет ID3-теги в mp3. Ошибку тегов не считаем смертельной: файл важнее."""
    if path.suffix.lower() != ".mp3":
        return

    from mutagen.id3 import ID3, ID3NoHeaderError, TALB, TIT2, TPE1, TRCK

    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()

    tags.delall("TIT2")
    tags.add(TIT2(encoding=3, text=title))
    if artist:
        tags.delall("TPE1")
        tags.add(TPE1(encoding=3, text=artist))
    if album:
        tags.delall("TALB")
        tags.add(TALB(encoding=3, text=album))
    if track_no:
        tags.delall("TRCK")
        tags.add(TRCK(encoding=3, text=str(track_no)))

    tags.save(path)


def atomic_move(source: Path, target: Path) -> None:
    """Переносим готовый файл на место одной операцией: старую копию не теряем."""
    target.parent.mkdir(parents=True, exist_ok=True)
    source.replace(target)
