"""Метаданные ролика YouTube для фонового обогащения трека.

Модуль не ходит в сеть сам по себе: `fetch_meta` запускает `yt-dlp` отдельным
подпроцессом (`--dump-single-json --skip-download ytsearch3:...`), а чистая
часть (`pick_candidate`, `parse_search_output`) проверяется тестами без сети.
Сырые URL/вывод в лог не пишутся: в них бывают подписанные ссылки.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from typing import Any, Mapping

from .track_genres import sanitize_source_meta

log = logging.getLogger("dmu.youtube_meta")

YTDLP_TIMEOUT = 30.0
SEARCH_LIMIT = 3

SPACES = re.compile(r"\s+")
PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
WORD = re.compile(r"\w+", re.UNICODE)

# Не тот ролик: караоке, минус, кавер или обработанная версия. Для метаданных
# лучше не найти ничего, чем взять теги чужой/искажённой загрузки.
HARD_REJECT = (
    "karaoke",
    "караоке",
    "instrumental",
    "instrumental version",
    "минус",
    "минусовка",
    "backing track",
    "cover",
    "кавер",
    "slowed",
    "reverb",
    "nightcore",
)
PENALTIES = {
    "8d": -25,
    "live": -10,
    "концерт": -10,
    "remix": -5,
}
OFFICIAL_MARKERS = ("official", "vevo", "topic", "премьера", "official audio")


def _norm(text: Any) -> str:
    raw = PUNCT.sub(" ", str(text or "").casefold())
    return SPACES.sub(" ", raw).strip()


def _has_marker(text: str, marker: str) -> bool:
    if not text or not marker:
        return False
    return re.search(rf"(?<!\w){re.escape(marker)}(?!\w)", text) is not None


def _entry_title(entry: Mapping[str, Any]) -> str:
    return str(entry.get("title") or "")


def _entry_uploader(entry: Mapping[str, Any]) -> str:
    return str(entry.get("uploader") or entry.get("channel") or entry.get("artist") or "")


def score_candidate(
    entry: Mapping[str, Any],
    artist: str,
    title: str,
    expected_duration: int | None = None,
) -> int:
    """Насколько ролик похож на нужный трек. Отрицательное — не брать."""
    title_text = _norm(_entry_title(entry))
    uploader_text = _norm(_entry_uploader(entry))
    combined = f"{title_text} {uploader_text}"
    if any(_has_marker(combined, _norm(marker)) for marker in HARD_REJECT):
        return -100

    want_title = _norm(title)
    want_artist = _norm(artist)
    if want_title and want_title not in title_text:
        return -100
    score = 20 if want_title else 0

    artist_text = _norm(entry.get("artist"))
    if want_artist:
        if (
            want_artist not in title_text
            and want_artist not in uploader_text
            and want_artist not in artist_text
        ):
            return -100
        score += 20

    duration = entry.get("duration")
    if expected_duration and isinstance(duration, (int, float)) and not isinstance(duration, bool):
        diff = abs(int(duration) - int(expected_duration))
        if diff <= 3:
            score += 20
        elif diff <= 10:
            score += 10
        elif diff > 60:
            return -100

    if any(_has_marker(combined, _norm(marker)) for marker in OFFICIAL_MARKERS):
        score += 10
    for marker, penalty in PENALTIES.items():
        if _has_marker(title_text, _norm(marker)):
            score += penalty
    return score


def pick_candidate(
    entries: Any,
    artist: str,
    title: str,
    expected_duration: int | None = None,
) -> dict | None:
    """Лучший ролик из выдачи поиска; при равенстве — первый в выдаче."""
    if not isinstance(entries, list):
        return None
    scored: list[tuple[int, int, dict]] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        score = score_candidate(entry, artist, title, expected_duration)
        if score > 0:
            scored.append((score, index, entry))
    if not scored:
        return None
    scored.sort(key=lambda item: (-item[0], item[1]))
    return scored[0][2]


def parse_search_output(stdout: str) -> list[dict]:
    """JSON `yt-dlp --dump-single-json` → список роликов. Мусор → пусто."""
    try:
        payload = json.loads(stdout or "")
    except (TypeError, ValueError):
        return []
    if isinstance(payload, dict):
        entries = payload.get("entries")
        if isinstance(entries, list):
            return [item for item in entries if isinstance(item, dict)]
        if payload.get("id") and payload.get("title"):
            return [payload]
        return []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def _entry_meta(entry: Mapping[str, Any]) -> dict:
    def _text(value: Any, limit: int = 300) -> str:
        return str(value or "").strip()[:limit]

    def _list(value: Any, limit: int) -> list[str]:
        if not isinstance(value, (list, tuple)):
            return []
        items: list[str] = []
        for raw in value:
            if not isinstance(raw, str):
                continue
            text = raw.strip()[:300]
            if text:
                items.append(text)
            if len(items) >= limit:
                break
        return items

    meta: dict[str, Any] = {
        "id": _text(entry.get("id"), 100),
        "title": _text(entry.get("title")),
        "uploader": _text(entry.get("uploader") or entry.get("channel")),
        "tags": _list(entry.get("tags"), 50),
        "categories": _list(entry.get("categories"), 10),
    }
    duration = entry.get("duration")
    if isinstance(duration, (int, float)) and not isinstance(duration, bool):
        meta["duration"] = int(duration)
    for key in ("artist", "track", "album", "release_date", "release_year"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            meta[key] = _text(value)
        elif isinstance(value, int) and not isinstance(value, bool):
            meta[key] = value
    if entry.get("webpage_url"):
        meta["webpage_url"] = _text(entry.get("webpage_url"))
    return {key: value for key, value in meta.items() if value not in ("", None, [], {})}


def ytdlp_command(query: str) -> list[str]:
    """Команда метаданных: поиск и полный JSON, без скачивания файла."""
    cleaned = SPACES.sub(" ", (query or "").strip())
    return [
        sys.executable,
        "-m",
        "yt_dlp",
        "--dump-single-json",
        "--skip-download",
        "--no-playlist",
        "--no-warnings",
        "--quiet",
        "--ignore-errors",
        f"ytsearch{SEARCH_LIMIT}:{cleaned}",
    ]


def fetch_meta(
    artist: str,
    title: str,
    duration: int | None = None,
    *,
    timeout: float = YTDLP_TIMEOUT,
) -> dict | None:
    """Метаданные лучшего совпадения YouTube или `None` при сбое.

    `{"status": "no_match"}` — поиск отработал, но подходящего ролика нет:
    это валидный пустой ответ, его можно кэшировать коротким TTL. `None` —
    сбой процесса/сети/JSON, его не кэшируем как факт.
    """
    query = SPACES.sub(" ", f"{artist or ''} {title or ''}").strip()
    if not query:
        return None
    try:
        done = subprocess.run(
            ytdlp_command(query),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("yt-dlp метаданные не отработал: %s", type(exc).__name__)
        return None
    # `--ignore-errors` отдаёт код 1, если в выдаче встретился хотя бы один
    # недоступный ролик, но валидный JSON при этом уже записан в stdout.
    # Раньше такой ответ выбрасывался и обогащение вечно падало на каждом
    # треке; разбираем JSON, а код проверяем только при пустом/битом stdout.
    raw = done.stdout or ""
    if not raw.strip():
        if done.returncode != 0:
            log.warning("yt-dlp метаданные завершился с кодом %s", done.returncode)
        return None
    try:
        json.loads(raw)
    except (TypeError, ValueError):
        if done.returncode != 0:
            log.warning("yt-dlp метаданные завершился с кодом %s", done.returncode)
        log.warning("yt-dlp метаданные вернули не JSON")
        return None
    if done.returncode != 0:
        log.info("yt-dlp метаданные вернул частичный JSON (код %s)", done.returncode)
    entries = parse_search_output(done.stdout)
    best = pick_candidate(entries, artist, title, duration)
    if best is None:
        return {"status": "no_match"}
    meta = sanitize_source_meta(_entry_meta(best))
    if meta is None:
        return {"status": "no_match"}
    return meta


__all__ = [
    "HARD_REJECT",
    "PENALTIES",
    "SEARCH_LIMIT",
    "YTDLP_TIMEOUT",
    "fetch_meta",
    "parse_search_output",
    "pick_candidate",
    "score_candidate",
    "ytdlp_command",
]
