"""Чистый разбор RSS/iTunes-лент подкастов.

Ни сети, ни БД: только XML → нормализованные шоу и выпуски. Сеть и хранение
живут в `podcasts.py`, поэтому незнакомая разметка ловится тестами на
сохранённых фикстурах, а не в проде.
"""

from __future__ import annotations

import hashlib
import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

MAX_DESCRIPTION_CHARS = 4000
MAX_EPISODES = 500

_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_DURATION_RE = re.compile(r"^\s*(?:(\d+):)?(\d{1,2}):(\d{1,2})(?:\.\d+)?\s*$")
_SECONDS_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")

# Теги языка, которые считаем «русским» (после lower() и отрезания региона).
_RUSSIAN_LANGS = frozenset({"ru", "russian", "rus"})
_MISSING_LANGS = frozenset({"", "und", "unknown"})


class PodcastRssError(ValueError):
    """Лента не XML или в ней нет канала."""


@dataclass(frozen=True)
class ParsedEpisode:
    id: str
    guid: str | None
    title: str
    description: str | None
    published_at: str | None
    duration: int | None
    audio_url: str
    mime: str | None
    size: int | None
    cover_url: str | None


@dataclass(frozen=True)
class ParsedFeed:
    title: str
    author: str | None
    description: str | None
    language: str | None
    cover_url: str | None
    link: str | None
    episodes: list[ParsedEpisode]


def _local(tag: str) -> str:
    """`{namespace}local` → `local`."""
    return tag.rsplit("}", 1)[-1].lower()


def _child(parent: ET.Element, *names: str) -> ET.Element | None:
    wanted = {name.lower() for name in names}
    for node in list(parent):
        if _local(node.tag) in wanted:
            return node
    return None


def _text(parent: ET.Element, *names: str) -> str | None:
    node = _child(parent, *names)
    if node is None:
        return None
    value = (node.text or "").strip()
    return value or None


def _attr(parent: ET.Element, tag: str, attr: str) -> str | None:
    node = _child(parent, tag)
    if node is None:
        return None
    value = (node.get(attr) or "").strip()
    return value or None


def clean_text(raw: str | None, limit: int = MAX_DESCRIPTION_CHARS) -> str | None:
    """HTML-описание → читаемый текст без тегов, обрезанный по лимиту."""
    if not raw:
        return None
    text = _TAG_RE.sub(" ", raw)
    text = html.unescape(text)
    text = _SPACE_RE.sub(" ", text).strip()
    if not text:
        return None
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def parse_duration(value: str | None) -> int | None:
    """Длительность из `itunes:duration`: секунды, `MM:SS` или `HH:MM:SS`."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    match = _DURATION_RE.match(raw)
    if match:
        hours = int(match.group(1) or 0)
        minutes = int(match.group(2))
        seconds = int(match.group(3))
        if minutes > 59 or seconds > 59:
            return None
        total = hours * 3600 + minutes * 60 + seconds
        return total if total > 0 else None
    match = _SECONDS_RE.match(raw)
    if match:
        total = int(float(match.group(1)))
        return total if total > 0 else None
    return None


def parse_pub_date(value: str | None) -> str | None:
    """RFC 2822 или ISO-дата → единый UTC ISO `YYYY-MM-DDTHH:MM:SSZ`."""
    if not value:
        return None
    raw = value.strip()
    if not raw:
        return None
    moment: datetime | None = None
    try:
        moment = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        moment = None
    if moment is None:
        iso = raw.replace("Z", "+00:00")
        try:
            moment = datetime.fromisoformat(iso)
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(timezone.utc).replace(microsecond=0)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def stable_episode_id(show_id: str, guid: str | None, audio_url: str) -> str:
    """Стабильный id выпуска: `guid`, иначе нормализованный enclosure URL."""
    key = (guid or "").strip() or (audio_url or "").strip()
    digest = hashlib.sha1(f"{show_id}\0{key}".encode("utf-8")).hexdigest()[:16]
    return f"pe_{digest}"


def is_russian_feed(language: str | None, title: str | None, description: str | None) -> bool:
    """Русскоязычная ли лента (Q7).

    Явный тег решает вопрос: `ru`/`russian`/`ru-RU` — да, любой другой непустой
    язык — нет. Без тега (или `und`) пускаем только при кириллице и в названии,
    и в описании.
    """
    tag = (language or "").strip().lower()
    if tag:
        primary = re.split(r"[-_]", tag, maxsplit=1)[0]
        if primary not in _MISSING_LANGS:
            return primary in _RUSSIAN_LANGS
    title_ok = bool(_CYRILLIC_RE.search(title or ""))
    description_ok = bool(_CYRILLIC_RE.search(description or ""))
    return title_ok and description_ok


def _is_audio_enclosure(url: str, mime: str | None) -> bool:
    if not url.lower().startswith(("http://", "https://")):
        return False
    kind = (mime or "").strip().lower()
    if kind:
        return kind.startswith("audio/")
    # Тип не указан: пропускаем только если расширение не выглядит как видео.
    path = urlsplit(url).path.lower()
    return not path.endswith((".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi"))


def _parse_episode(item: ET.Element, show_id: str, show_cover: str | None) -> ParsedEpisode | None:
    enclosure = _child(item, "enclosure")
    if enclosure is None:
        return None
    audio_url = (enclosure.get("url") or "").strip()
    mime = (enclosure.get("type") or "").strip() or None
    if not _is_audio_enclosure(audio_url, mime):
        return None

    guid = _text(item, "guid")
    title = clean_text(_text(item, "title"), limit=500) or "Без названия"
    description = clean_text(
        _text(item, "description", "summary", "encoded"),
    )
    published_at = parse_pub_date(_text(item, "pubdate", "published", "updated"))
    duration = parse_duration(_text(item, "duration"))

    size_raw = (enclosure.get("length") or "").strip()
    size = int(size_raw) if size_raw.isdigit() else None

    cover_node = _child(item, "image")
    cover_url = None
    if cover_node is not None:
        cover_url = (cover_node.get("href") or "").strip() or (cover_node.text or "").strip() or None
    if not cover_url and show_cover:
        cover_url = show_cover

    return ParsedEpisode(
        id=stable_episode_id(show_id, guid, audio_url),
        guid=guid,
        title=title,
        description=description,
        published_at=published_at,
        duration=duration,
        audio_url=audio_url,
        mime=mime,
        size=size,
        cover_url=cover_url,
    )


def parse_feed(xml_bytes: bytes | str, show_id: str = "show") -> ParsedFeed:
    """RSS-лента → `ParsedFeed`. Битый XML или отсутствие `channel` — ошибка."""
    if isinstance(xml_bytes, str):
        payload = xml_bytes.encode("utf-8")
    else:
        payload = xml_bytes or b""
    if not payload.strip():
        raise PodcastRssError("пустая лента")
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise PodcastRssError(f"битый XML: {exc}") from exc

    channel = _child(root, "channel") if _local(root.tag) != "channel" else root
    if channel is None:
        raise PodcastRssError("в ленте нет channel")

    title = clean_text(_text(channel, "title"), limit=500) or "Без названия"
    author = clean_text(_text(channel, "author", "managingeditor"), limit=300)
    description = clean_text(_text(channel, "description", "summary", "subtitle"))
    language = _text(channel, "language")

    image_node = _child(channel, "image")
    cover_url = None
    if image_node is not None:
        # RSS <image><url>…</url></image> или iTunes <itunes:image href="…"/>.
        cover_url = (
            _text(image_node, "url")
            or (image_node.get("href") or "").strip()
            or None
        )
    link = _text(channel, "link")

    episodes: list[ParsedEpisode] = []
    seen: set[str] = set()
    for item in list(channel):
        if _local(item.tag) != "item":
            continue
        parsed = _parse_episode(item, show_id, cover_url)
        if parsed is None or parsed.id in seen:
            continue
        seen.add(parsed.id)
        episodes.append(parsed)
        if len(episodes) >= MAX_EPISODES:
            break

    return ParsedFeed(
        title=title,
        author=author,
        description=description,
        language=language,
        cover_url=cover_url,
        link=link,
        episodes=episodes,
    )
