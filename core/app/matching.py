"""Идентичность трека: один и тот же звук в разных изданиях — один трек.

Ключ сравнения: нормализованный артист + ядро названия (без пометок изданий)
+ длительность с окном. Здесь только чистые функции: ни базы, ни сети.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

# Пометки версий в скобках: для человека «Song» и «Song (Remastered 2011)» —
# один трек, а волна с двумя версиями подряд выглядит сломанной. Ремиксы и
# ремиксы-издания здесь не перечислены намеренно: они остаются отдельными.
VERSION_MARKERS = re.compile(
    r"[\(\[\{]\s*(?:"
    r"remaster(?:ed)?(?:[^\)\]\}]*)|"
    r"deluxe(?:[^\)\]\}]*)|"
    r"radio\s*edit|radio\s*version|single\s*version|album\s*version|"
    r"(?:explicit|clean)|(?:instrumental|inst\.)|"
    r"live(?:\s+at[^\)\]\}]*)?|(?:acoustic|unplugged)(?:[^\)\]\}]*)|"
    r"demo(?:[^\)\]\}]*)|mono|stereo|"
    r"feat\.[^\)\]\}]*|ft\.[^\)\]\}]*|"
    r"bonus\s*track|(?:from|из)\s+[^\)\]\}]*"
    r")\s*[\)\]\}]",
    re.IGNORECASE,
)
# То же самое, но дефисом в конце: «Song - Remastered 2011», «Song - Radio Edit».
VERSION_SUFFIX = re.compile(
    r"\s+[-–—]\s*(?:remaster(?:ed)?|deluxe|radio\s*edit|single\s*version|"
    r"album\s*version|instrumental|live|acoustic|mono|stereo)\b.*$",
    re.IGNORECASE,
)

_NON_WORD = re.compile(r"[_\W]+", re.UNICODE)
MIN_DURATION_WINDOW = 45.0
DURATION_SHARE = 0.15


def normalize_text(text: Any) -> str:
    """Регистр, ё→е, пунктуация и лишние пробелы — к одному виду."""
    lowered = str(text or "").casefold().replace("ё", "е")
    return " ".join(_NON_WORD.sub(" ", lowered).split())


def norm_title(text: Any) -> str:
    """Ядро названия без пометок изданий, затем обычная нормализация."""
    raw = str(text or "")
    raw = VERSION_MARKERS.sub(" ", raw)
    raw = VERSION_SUFFIX.sub("", raw)
    return normalize_text(raw)


def track_key(artist: Any, title: Any) -> tuple[str, str]:
    """Ключ «этот же трек»: нормализованный артист + ядро названия."""
    return normalize_text(artist), norm_title(title)


def duration_match(left: Any, right: Any) -> bool:
    """Совместимы ли длительности: окно max(45 с, 15%) или пустая длина."""
    try:
        first = int(left or 0)
    except (TypeError, ValueError):
        first = 0
    try:
        second = int(right or 0)
    except (TypeError, ValueError):
        second = 0
    if first <= 0 or second <= 0:
        # Нет данных — не повод считать треки разными: решает пара артист+название.
        return True
    window = max(MIN_DURATION_WINDOW, max(first, second) * DURATION_SHARE)
    return abs(first - second) <= window


def canonical_sort_key(meta: Mapping[str, Any]) -> tuple:
    """Ключ выбора канона: меньше — лучше.

    Сначала больше связей (`links`), затем наличие скачанного файла (`has_file`),
    затем раньше создан (`created_at`), затем меньший id.
    """
    return (
        -int(meta.get("links") or 0),
        -int(bool(meta.get("has_file"))),
        str(meta.get("created_at") or ""),
        str(meta.get("track_id") or ""),
    )


def pick_canonical(metas: list[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """Лучший кандидат на главную копию; пустой список — None."""
    if not metas:
        return None
    return min(metas, key=canonical_sort_key)


__all__ = [
    "DURATION_SHARE",
    "MIN_DURATION_WINDOW",
    "VERSION_MARKERS",
    "VERSION_SUFFIX",
    "canonical_sort_key",
    "duration_match",
    "norm_title",
    "normalize_text",
    "pick_canonical",
    "track_key",
]
