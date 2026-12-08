"""Импорт библиотеки: список строк → карточки каталога → задания на скачивание.

Три шага, чтобы можно было проверить совпадения до того, как что-то полетит в очередь:
parse → resolve → commit. Ничего не пишется в библиотеку, пока не позвали commit.
"""

from __future__ import annotations

import asyncio
import re
import sqlite3
from dataclasses import dataclass, asdict

from . import catalog

# Разделители: дефис/тире (только с пробелами вокруг, иначе порежем «AC/DC» и «Back-in-Black»),
# табуляция и вертикальная черта (они разделяют и без пробелов).
SEPARATORS = re.compile(r"\s+[-–—]\s+|\t+|\s*\|\s*")
PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
SPACES = re.compile(r"\s+")
MAX_LINES = 500

# Сколько строк ищем одновременно. Deezer держит ~10 запросов/с, шесть
# параллельных дают ~3 с на строку вместо 1.8 с последовательных и не ловят 429.
CONCURRENCY = 6


@dataclass
class ParsedLine:
    raw: str
    artist: str
    title: str

    def as_dict(self) -> dict:
        return asdict(self)


def _normalize(text: str) -> str:
    return SPACES.sub(" ", PUNCT.sub(" ", text.lower())).strip()


def parse_text(text: str) -> list[ParsedLine]:
    """Разбирает список треков. Понимает «Artist - Title», «Artist – Title», табы, «|».

    Строки, где разделителя нет или одна из частей пустая, отбрасываются: угадывать
    «что тут артист» по одному слову — верный способ накачать мусора.
    """
    parsed: list[ParsedLine] = []
    seen: set[str] = set()

    for raw_line in (text or "").splitlines():
        raw = raw_line.strip()
        if not raw or raw.startswith("#"):
            continue
        raw = re.sub(r"^\d+[.)]\s*", "", raw)  # нумерация в списке
        parts = SEPARATORS.split(raw, maxsplit=1)
        if len(parts) != 2:
            continue
        artist, title = parts[0].strip(), parts[1].strip()
        if not artist or not title:
            continue
        key = f"{_normalize(artist)}|{_normalize(title)}"
        if key in seen:
            continue
        seen.add(key)
        if len(parsed) >= MAX_LINES:
            break
        parsed.append(ParsedLine(raw=raw, artist=artist, title=title))

    return parsed


def _score(candidate: dict, line: ParsedLine) -> int:
    """Насколько кандидат из каталога похож на строку. Больше — лучше."""
    want_title = _normalize(line.title)
    got_title = _normalize(candidate.get("title") or "")
    want_artist = _normalize(line.artist)
    got_artist = _normalize(candidate.get("artist") or "")

    score = 0
    if got_title == want_title:
        score += 4
    elif want_title and (want_title in got_title or got_title in want_title):
        score += 2
    else:
        return -1

    if got_artist == want_artist:
        score += 3
    elif want_artist and (want_artist in got_artist or got_artist in want_artist):
        score += 1
    else:
        return -1

    return score


async def resolve(db_path, lines: list[ParsedLine], per_line: int = 4) -> list[dict]:
    """Ищет каждую строку в каталоге и выбирает лучшее совпадение.

    Строки ищутся параллельно (не больше `CONCURRENCY` запросов одновременно):
    последовательный цикл стоил ~1.8 с на строку, и импорт сотни строк упирался
    в таймаут клиента. Порядок ответов сохраняется — его задаёт порядок строк.
    """
    semaphore = asyncio.Semaphore(CONCURRENCY)

    async def one(line: ParsedLine) -> dict:
        query = f"{line.artist} {line.title}"
        async with semaphore:
            try:
                found = await catalog.search(db_path, query, per_line)
            except catalog.CatalogError as exc:
                return {"line": line.as_dict(), "matched": False, "error": str(exc), "track": None}

        candidates = found.get("tracks", [])
        best: dict | None = None
        best_score = -1
        for candidate in candidates:
            score = _score(candidate, line)
            if score > best_score:
                best, best_score = candidate, score

        return {
            "line": line.as_dict(),
            "matched": best is not None,
            "track": best,
            "score": best_score,
        }

    return list(await asyncio.gather(*(one(line) for line in lines)))


def commit(conn: sqlite3.Connection, tracks: list[dict], save_wanted) -> dict:
    """Кладёт найденные треки в библиотеку и ставит задания. Возвращает сводку."""
    added = 0
    skipped = 0
    for track in tracks:
        if not track or not track.get("id") or not track.get("title"):
            skipped += 1
            continue
        save_wanted(conn, track)
        added += 1
    return {"added": added, "skipped": skipped}
