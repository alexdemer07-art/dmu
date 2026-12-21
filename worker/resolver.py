"""Поиск и скачивание: HitMo и yt-dlp как два источника.

Порядок источников зависит от письменности запроса: для кириллицы первым идёт
HitMo (на YouTube русский матерный трек часто подменён радиоверсией), для
латиницы — yt-dlp. Источник, который ничего не нашёл, просто передаёт ход второму.

Логика выбора версии вынесена в чистые функции (`score_candidate`, `pick_best`,
`pick_hitmo_best`, `source_order`) — их можно проверять тестами без сети. Сеть
трогают только `search` и `download_track`.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from . import hitmo

log = logging.getLogger("dmu.worker.resolver")

SPACES = re.compile(r"\s+")
PUNCT = re.compile(r"[^\w\s]", re.UNICODE)

SOURCE_HITMO = "hitmo"
SOURCE_YTDLP = "yt-dlp"
SOURCES = (SOURCE_YTDLP, SOURCE_HITMO)

# Пометки версии без цензуры: их ищем первыми и за них даём бонус.
UNCENSORED_MARKERS = ("без цензуры", "uncensored", "explicit", "нецензурн")

# Это вообще не тот файл: караоке, минус, инструментал. Не штраф, а отказ.
HARD_REJECT = ("karaoke", "караоке", "instrumental", "минус", "backing track", "минусовка")

# Признаки «похоже, но не то»: штрафуем, но не выбрасываем.
PENALTIES = {
    "cover": -30,
    "кавер": -30,
    "8d": -25,
    "nightcore": -20,
    "slowed": -15,
    "reverb": -15,
    "live": -10,
    "концерт": -10,
    "remix": -5,
}

# Официальные каналы и topic-треки: обычно это и есть нужная версия.
OFFICIAL_MARKERS = ("official", "vevo", "topic", "премьера", "official audio")


@dataclass
class Candidate:
    id: str
    title: str
    duration: int | None
    uploader: str | None
    url: str
    # Откуда кандидат: "yt-dlp" или "hitmo". От этого зависит способ скачивания.
    source: str = SOURCE_YTDLP
    # Дата загрузки (YYYYMMDD) — есть только у HitMo: у старых копий звук обычно целее.
    date: int | None = None
    # Компактный срез метаданных исходника (YouTube): сервер сохраняет его в
    # `track_sources` и строит per-track жанры. У HitMo метаданных нет.
    meta: dict | None = None

    @classmethod
    def from_ytdlp(cls, entry: dict) -> "Candidate":
        video_id = str(entry.get("id") or "")
        return cls(
            id=video_id,
            title=entry.get("title") or "",
            duration=int(entry["duration"]) if entry.get("duration") else None,
            uploader=entry.get("uploader") or entry.get("channel"),
            url=entry.get("webpage_url") or f"https://www.youtube.com/watch?v={video_id}",
            meta=_entry_meta(entry),
        )

    @classmethod
    def from_hitmo(cls, track: hitmo.HitmoTrack) -> "Candidate":
        """Исполнитель у HitMo лежит отдельным полем — кладём его в `uploader`."""
        return cls(
            id=track.id,
            title=track.title,
            duration=track.duration,
            uploader=track.artist,
            url=track.url or "",
            source=SOURCE_HITMO,
            date=track.date,
        )


def _entry_meta(entry: dict) -> dict:
    """Компактные метаданные ролика YouTube: только то, что нужно серверу."""
    def _text(value: object, limit: int = 300) -> str:
        return str(value or "").strip()[:limit]

    def _list(value: object, limit: int) -> list[str]:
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

    meta: dict = {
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


def normalize(text: str) -> str:
    return SPACES.sub(" ", PUNCT.sub(" ", (text or "").lower())).strip()


def score_candidate(candidate: Candidate, artist: str, title: str, expected_duration: int | None) -> int:
    """Насколько кандидат похож на нужный трек. Отрицательное — браковать."""
    haystack = normalize(candidate.title)
    want_title = normalize(title)
    want_artist = normalize(artist or "")
    lowered = candidate.title.lower()

    if any(marker in lowered for marker in HARD_REJECT):
        return -100

    score = 0
    if want_title and want_title not in haystack:
        return -100
    score += 20

    if want_artist:
        if want_artist in haystack or want_artist in normalize(candidate.uploader or ""):
            score += 20
        else:
            return -100

    if expected_duration and candidate.duration:
        diff = abs(candidate.duration - expected_duration)
        if diff <= 3:
            score += 20
        elif diff <= 10:
            score += 10
        elif diff > 60:
            return -100

    if any(marker in lowered for marker in UNCENSORED_MARKERS):
        score += 15

    if any(marker in lowered or marker in normalize(candidate.uploader or "") for marker in OFFICIAL_MARKERS):
        score += 10

    for word, penalty in PENALTIES.items():
        if word in lowered:
            score += penalty

    return score


def pick_best(
    candidates: list[Candidate], artist: str, title: str, expected_duration: int | None
) -> Candidate | None:
    scored = [(score_candidate(item, artist, title, expected_duration), item) for item in candidates]
    scored = [(score, item) for score, item in scored if score > 0]
    if not scored:
        return None
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[0][1]


def pick_hitmo_best(
    tracks: list[hitmo.HitmoTrack], artist: str, title: str, expected_duration: int | None
) -> Candidate | None:
    """Тот же отбор, что и для yt-dlp, плюс предпочтение старой копии.

    На HitMo один и тот же трек лежит десятками загрузок. Счёт у них часто
    одинаковый, и тогда выигрывает самая ранняя по дате в ссылке: поздние
    перезаливы обычно и есть пережатые или обрезанные версии.
    """
    scored: list[tuple[int, int, Candidate]] = []
    for track in tracks:
        candidate = Candidate.from_hitmo(track)
        if not candidate.url:
            continue
        score = score_candidate(candidate, artist, title, expected_duration)
        if score <= 0:
            continue
        # Без даты — в конец: 99999999 больше любой реальной даты.
        scored.append((score, track.date or 99999999, candidate))

    if not scored:
        return None
    scored.sort(key=lambda triple: (-triple[0], triple[1]))
    return scored[0][2]


def has_cyrillic(text: str) -> bool:
    return any("\u0400" <= char <= "\u04ff" for char in text or "")


def source_order(artist: str, title: str) -> list[str]:
    """Кириллица → сначала HitMo, латиница → сначала yt-dlp.

    Русский матерный трек на YouTube легко подменяется цензурной радиоверсией,
    а HitMo хранит именно ту копию, которую человек слушал.
    """
    if has_cyrillic(f"{artist} {title}"):
        return [SOURCE_HITMO, SOURCE_YTDLP]
    return [SOURCE_YTDLP, SOURCE_HITMO]


def build_queries(artist: str, title: str) -> list[str]:
    """Порядок запросов для yt-dlp: сначала версия без цензуры, потом обычная."""
    base = f"{artist} {title}".strip()
    return [f"{base} без цензуры", base, f"{base} uncensored"]


def _ydl_options(ffmpeg_dir: str | None) -> dict:
    options: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "nocheckcertificate": True,
        "socket_timeout": 20,
        "retries": 2,
    }
    if ffmpeg_ready(ffmpeg_dir):
        options["ffmpeg_location"] = ffmpeg_dir
    return options


CONTENT_TYPES = {
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "webm": "audio/webm",
    "opus": "audio/opus",
    "ogg": "audio/ogg",
    "flac": "audio/flac",
}


def ffmpeg_ready(ffmpeg_dir: str | None) -> bool:
    """Есть ли рядом и ffmpeg, и ffprobe: без пары yt-dlp отказывается постобрабатывать."""
    if not ffmpeg_dir:
        return False
    base = Path(ffmpeg_dir)
    return all((base / name).is_file() for name in ("ffmpeg.exe", "ffprobe.exe")) or all(
        (base / name).is_file() for name in ("ffmpeg", "ffprobe")
    )


def search(
    artist: str,
    title: str,
    expected_duration: int | None = None,
    limit: int = 5,
    ffmpeg_dir: str | None = None,
    hitmo_mirrors: tuple[str, ...] | list[str] | None = None,
) -> Candidate | None:
    """Ищет кандидатов по источникам в порядке `source_order`. None — нет ничего.

    Источники независимы: если первый ничего приличного не нашёл или упал,
    пробуем второй. Упасть должны оба, чтобы задание провалилось.
    """
    for source in source_order(artist, title):
        if source == SOURCE_HITMO:
            candidate = _search_hitmo(artist, title, expected_duration, limit, hitmo_mirrors)
        else:
            candidate = _search_ytdlp(artist, title, expected_duration, limit, ffmpeg_dir)
        if candidate is not None:
            return candidate
        log.info("источник %s ничего не дал: %s - %s", source, artist, title)
    return None


def _search_ytdlp(
    artist: str,
    title: str,
    expected_duration: int | None,
    limit: int,
    ffmpeg_dir: str | None,
) -> Candidate | None:
    """Ищет кандидатов в YouTube и выбирает лучшего."""
    import yt_dlp

    options = _ydl_options(ffmpeg_dir)
    for query in build_queries(artist, title):
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
        except Exception:  # noqa: BLE001 — любая ошибка источника = пробуем следующий запрос
            continue

        entries = (info or {}).get("entries") or []
        candidates = [Candidate.from_ytdlp(entry) for entry in entries if entry]
        best = pick_best(candidates, artist, title, expected_duration)
        if best is not None:
            return best
    return None


def _search_hitmo(
    artist: str,
    title: str,
    expected_duration: int | None,
    limit: int,
    mirrors: tuple[str, ...] | list[str] | None,
) -> Candidate | None:
    """Ищет на HitMo. Сеть здесь не наша забота: разбор и запросы в `hitmo`."""
    try:
        tracks = hitmo.search(artist, title, mirrors=mirrors or hitmo.DEFAULT_MIRRORS, limit=limit)
    except Exception as exc:  # noqa: BLE001 — неофициальный источник, падать нельзя
        log.warning("hitmo недоступен: %s", exc)
        return None
    return pick_hitmo_best(tracks, artist, title, expected_duration)


def download_track(
    candidate: Candidate, destination: Path, ffmpeg_dir: str | None = None
) -> tuple[Path, str, str]:
    """Качает аудио из того источника, откуда пришёл кандидат."""
    if candidate.source == SOURCE_HITMO:
        return hitmo.download(candidate.url, destination)
    return _download_ytdlp(candidate, destination, ffmpeg_dir)


def _download_ytdlp(
    candidate: Candidate, destination: Path, ffmpeg_dir: str | None = None
) -> tuple[Path, str, str]:
    """Качает аудио с YouTube. Возвращает (путь, суффикс, content-type).

    Если ffmpeg нет — качаем в родном формате (m4a/webm) без конвертации: лучше файл
    в m4a, чем честная ошибка «поставьте ffmpeg».
    """
    import yt_dlp

    destination.parent.mkdir(parents=True, exist_ok=True)
    convert = ffmpeg_ready(ffmpeg_dir)
    temp_template = str(destination.with_suffix("")) + ".%(ext)s"

    options = _ydl_options(ffmpeg_dir)
    options.update(
        {
            "format": "bestaudio/best",
            "outtmpl": temp_template,
            "noprogress": True,
        }
    )
    if convert:
        options["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "320",
            }
        ]

    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.download([candidate.url])

    produced = _find_produced(destination, "mp3" if convert else None)
    suffix = produced.suffix.lstrip(".").lower()
    return produced, suffix, CONTENT_TYPES.get(suffix, "application/octet-stream")


def _find_produced(destination: Path, expected_suffix: str | None) -> Path:
    """yt-dlp решает сам, какое расширение получится: ищем фактический файл."""
    if expected_suffix:
        expected = destination.with_suffix(f".{expected_suffix}")
        if expected.is_file():
            return expected

    pattern = f"{destination.stem}.*"
    candidates = [
        path
        for path in destination.parent.glob(pattern)
        if path.is_file() and path.suffix not in (".part", ".ytdl", ".tmp")
    ]
    if not candidates:
        raise RuntimeError("скачивание прошло, а файл не найден")
    candidates.sort(key=lambda path: path.stat().st_size, reverse=True)
    return candidates[0]
