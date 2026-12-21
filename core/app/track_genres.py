"""Per-track жанры: сырьё источников, нормализация и эффективный ответ.

Уровни жанров в Dmu:

- `artist_genres` (см. `genres.py`) — широкий жанр артиста;
- `track_sources` — сырые метаданные источника по конкретному треку
  (YouTube-теги/название, жанры альбома Deezer, MusicBrainz);
- `track_genres` — нормализованные листья/зонтики словаря Demer с источником,
  весом и признаком первичного.

Правило эффективного жанра трека: если у трека есть свои строки
`track_genres`, они и есть его жанры; `artist_genres` читается только как
fallback, когда своих строк нет. Функции модуля не ходят в сеть: запись сырья
делает `enrich`/`youtube_meta`, а здесь только разбор, хранение и пересчёт.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import genres
from .db import connect
from .tracks import resolve_track_id

STORED_SOURCES = frozenset(genres.SOURCE_WEIGHTS)
TRACK_GENRE_KINDS = ("leaf", "umbrella")
_VALID_NAMES = {"leaf": frozenset(genres.LEAVES), "umbrella": frozenset(genres.UMBRELLAS)}
_NAME_ORDER = {
    "leaf": {name: index for index, name in enumerate(genres.LEAVES)},
    "umbrella": {name: index for index, name in enumerate(genres.UMBRELLAS)},
}

# Валидация `source_meta` из метаданных YouTube: только известные поля, примитивы и
# ограниченные списки, иначе в базу можно принести произвольный JSON.
_SOURCE_META_KEYS = frozenset(
    {
        "id",
        "video_id",
        "ref",
        "title",
        "track",
        "artist",
        "album",
        "uploader",
        "channel",
        "duration",
        "tags",
        "categories",
        "release_date",
        "release_year",
        "webpage_url",
    }
)
_SOURCE_META_TEXT_LIMIT = 300
_SOURCE_META_TAG_LIMIT = 50
_SOURCE_META_CATEGORY_LIMIT = 10
_SOURCE_META_MAX_BYTES = 32 * 1024


def sanitize_source_meta(value: Any) -> dict | None:
    """Оставляет из метаданных источника только безопасный компактный срез.

    `None` — это не объект/пусто/не влезло. Лишние ключи и вложенные структуры
    выбрасываются, строки режутся, списки ограничены, общий JSON ≤ 32 КБ.
    """
    if not isinstance(value, Mapping):
        return None
    out: dict[str, Any] = {}
    for key, raw in value.items():
        if key not in _SOURCE_META_KEYS:
            continue
        if key in ("tags", "categories"):
            if not isinstance(raw, list):
                continue
            limit = (
                _SOURCE_META_TAG_LIMIT
                if key == "tags"
                else _SOURCE_META_CATEGORY_LIMIT
            )
            items: list[str] = []
            for item in raw:
                if not isinstance(item, str):
                    continue
                text = item.strip()[:_SOURCE_META_TEXT_LIMIT]
                if text:
                    items.append(text)
                if len(items) >= limit:
                    break
            if items:
                out[key] = items
        elif isinstance(raw, str):
            text = raw.strip()[:_SOURCE_META_TEXT_LIMIT]
            if text:
                out[key] = text
        elif isinstance(raw, bool):
            out[key] = raw
        elif isinstance(raw, (int, float)):
            out[key] = raw
    if not out:
        return None

    def _size(payload: dict) -> int:
        return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    for key in ("categories", "tags"):
        while key in out and _size(out) > _SOURCE_META_MAX_BYTES and out[key]:
            out[key].pop()
        if key in out and not out[key]:
            out.pop(key, None)
    if _size(out) > _SOURCE_META_MAX_BYTES:
        return None
    return out


def _empty_result() -> dict:
    return {
        "leaves": [],
        "umbrellas": [],
        "primary_leaf": None,
        "primary_umbrella": None,
        "sources": [],
    }


def _bare_artist(value: Any) -> str:
    raw = str(value or "").strip()
    return raw[3:] if raw.startswith("ar_") else raw


def _names(value: Any) -> list[str]:
    """Строка/список строк/список `{name}` → список строк без мусора."""
    if isinstance(value, str):
        return [value] if value.strip() else []
    if not isinstance(value, Iterable) or isinstance(value, Mapping):
        return []
    out: list[str] = []
    for item in value:
        if isinstance(item, str):
            if item.strip():
                out.append(item)
        elif isinstance(item, Mapping):
            name = item.get("name")
            if isinstance(name, str) and name.strip():
                out.append(name)
    return out


def _raw_names(source: str, meta: Mapping[str, Any]) -> list[str]:
    if source == "youtube":
        # Теги загрузчика + маркер поджанра в названии/поле track. Категории
        # YouTube («Music») — не жанр и намеренно не читаются.
        return (
            _names(meta.get("tags"))
            + _names(meta.get("title"))
            + _names(meta.get("track"))
        )
    if source == "deezer":
        return _names(meta.get("genres"))
    if source == "musicbrainz":
        return (
            _names(meta.get("genres"))
            + _names(meta.get("tags"))
            + _names(meta.get("items"))
        )
    return []


def evidence_from_meta(source: str, meta: Mapping[str, Any]) -> list[dict]:
    """Сырые метаданные одного источника → строки evidence.

    Возвращает `[{kind, name, source, weight}]`; неизвестные теги отсеиваются
    словарём `genres`. Для `youtube` действует строгий режим нормализации.
    """
    if source not in STORED_SOURCES:
        raise ValueError(f"неизвестный источник жанров трека: {source!r}")
    if not isinstance(meta, Mapping):
        raise ValueError("метаданные источника должны быть объектом")
    normalized_source = "youtube" if source == "youtube" else source
    data = genres.normalize(_raw_names(source, meta), source=normalized_source)
    weight = float(genres.SOURCE_WEIGHTS[source])
    rows: list[dict] = []
    for leaf in data.get("leaves") or ():
        rows.append(
            {"kind": "leaf", "name": leaf, "source": source, "weight": weight}
        )
    for umbrella in data.get("umbrellas") or ():
        rows.append(
            {"kind": "umbrella", "name": umbrella, "source": source, "weight": weight}
        )
    return rows


def _source_rank(source: str) -> float:
    return float(genres.SOURCE_WEIGHTS.get(source, -1.0))


def _order_key(row: Mapping[str, Any]) -> tuple:
    kind = str(row.get("kind"))
    name = str(row.get("name"))
    return (
        -float(row.get("weight") or 0.0),
        -_source_rank(str(row.get("source") or "")),
        _NAME_ORDER.get(kind, {}).get(name, 10_000),
        name,
    )


def merge_evidence(rows: Iterable[Mapping[str, Any]]) -> list[dict]:
    """Склеивает evidence из всех источников в упорядоченные строки хранения.

    Одинаковый `(kind, name, source)` схлопывается до максимального веса. Для
    каждого вида выбирается ровно один первичный (`is_primary=1`): самый
    весомый, при равенстве — более доверенный источник, затем порядок словаря.
    """
    deduped: dict[tuple[str, str, str], float] = {}
    for raw in rows:
        if not isinstance(raw, Mapping):
            continue
        kind = str(raw.get("kind") or "")
        name = str(raw.get("name") or "")
        source = str(raw.get("source") or "")
        if kind not in _VALID_NAMES or name not in _VALID_NAMES[kind] or not source:
            continue
        key = (kind, name, source)
        weight = float(raw.get("weight") or 0.0)
        if key not in deduped or weight > deduped[key]:
            deduped[key] = weight

    merged = [
        {"kind": kind, "name": name, "source": source, "weight": weight}
        for (kind, name, source), weight in deduped.items()
    ]
    merged.sort(key=_order_key)

    primary_keys: dict[str, tuple[str, str, str]] = {}
    for row in merged:
        kind = str(row["kind"])
        primary_keys.setdefault(kind, (kind, str(row["name"]), str(row["source"])))
    for row in merged:
        key = (str(row["kind"]), str(row["name"]), str(row["source"]))
        row["is_primary"] = 1 if key == primary_keys.get(str(row["kind"])) else 0
    return merged


def _decode_json(raw: Any) -> Any:
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _recompute(conn, track_id: str) -> list[dict]:
    """Пересчитывает `track_genres` трека из всех строк `track_sources`."""
    rows = conn.execute(
        "SELECT provider, payload FROM track_sources WHERE track_id = ? "
        "ORDER BY provider, fetched_at",
        (track_id,),
    ).fetchall()
    evidence: list[dict] = []
    for row in rows:
        meta = _decode_json(row["payload"])
        if not isinstance(meta, Mapping):
            continue
        try:
            evidence.extend(evidence_from_meta(str(row["provider"]), meta))
        except ValueError:
            continue
    merged = merge_evidence(evidence)
    conn.execute("DELETE FROM track_genres WHERE track_id = ?", (track_id,))
    for item in merged:
        conn.execute(
            "INSERT INTO track_genres(track_id, kind, name, source, weight, "
            "is_primary, updated_at) VALUES(?, ?, ?, ?, ?, ?, datetime('now'))",
            (
                track_id,
                item["kind"],
                item["name"],
                item["source"],
                item["weight"],
                int(item.get("is_primary") or 0),
            ),
        )
    return merged


def save_evidence(
    db_path: Path,
    track_id: str,
    source: str,
    meta: Mapping[str, Any],
) -> list[dict]:
    """Пишет сырьё источника и пересчитывает нормализованные жанры трека.

    Источник — `youtube`, `deezer` или `musicbrainz`. Сеть не трогается; при
    наличии alias'а запись уходит на канон.
    """
    if source not in STORED_SOURCES:
        raise ValueError(f"неизвестный источник жанров трека: {source!r}")
    if not isinstance(meta, Mapping):
        raise ValueError("метаданные источника должны быть объектом")
    target = str(track_id or "").strip()
    if not target:
        raise ValueError("пустой track_id")
    payload = json.dumps(dict(meta), ensure_ascii=False, sort_keys=True)
    raw_ref = (
        meta.get("video_id")
        or meta.get("id")
        or meta.get("ref")
        or meta.get("album_id")
    )
    ref = str(raw_ref) if raw_ref not in (None, "") else None
    with connect(db_path) as conn:
        canonical = resolve_track_id(conn, target)
        conn.execute(
            "INSERT INTO track_sources(track_id, provider, ref, payload, fetched_at) "
            "VALUES(?, ?, ?, ?, datetime('now')) "
            "ON CONFLICT(track_id, provider) DO UPDATE SET ref = excluded.ref, "
            "payload = excluded.payload, fetched_at = excluded.fetched_at",
            (canonical, source, ref, payload),
        )
        return _recompute(conn, canonical)


def _from_rows(rows: Iterable[Mapping[str, Any]]) -> dict:
    """Строки `track_genres` → эффективный ответ с дедупликацией имён."""
    unique: dict[tuple[str, str], dict] = {}
    for row in rows:
        kind = str(row["kind"])
        name = str(row["name"])
        source = str(row["source"])
        if kind not in _VALID_NAMES or name not in _VALID_NAMES[kind]:
            continue
        weight = float(row["weight"] or 0.0)
        key = (kind, name)
        current = unique.get(key)
        candidate = {
            "kind": kind,
            "name": name,
            "source": source,
            "weight": weight,
            "is_primary": int(row["is_primary"] or 0),
        }
        if current is None or _order_key(candidate) < _order_key(current):
            unique[key] = candidate

    ordered = sorted(unique.values(), key=_order_key)
    leaves = [row["name"] for row in ordered if row["kind"] == "leaf"]
    umbrellas = [row["name"] for row in ordered if row["kind"] == "umbrella"]
    primary_leaf = next(
        (row["name"] for row in ordered if row["kind"] == "leaf" and row["is_primary"]),
        leaves[0] if leaves else None,
    )
    primary_umbrella = next(
        (row["name"] for row in ordered if row["kind"] == "umbrella" and row["is_primary"]),
        umbrellas[0] if umbrellas else None,
    )
    sources: list[str] = []
    for row in ordered:
        if row["source"] not in sources:
            sources.append(row["source"])
    return {
        "leaves": leaves,
        "umbrellas": umbrellas,
        "primary_leaf": primary_leaf,
        "primary_umbrella": primary_umbrella,
        "sources": sources,
    }


def _decode_artist_genres(raw: Any) -> dict | None:
    data = _decode_json(raw)
    if not isinstance(data, Mapping):
        return None
    leaf_set = {str(item) for item in data.get("leaves") or () if isinstance(item, str)}
    umbrella_set = {
        str(item) for item in data.get("umbrellas") or () if isinstance(item, str)
    }
    leaves = [leaf for leaf in genres.LEAVES if leaf in leaf_set]
    umbrellas = [umb for umb in genres.UMBRELLAS if umb in umbrella_set]
    if not leaves and not umbrellas:
        return None
    return {
        "leaves": leaves,
        "umbrellas": umbrellas,
        "primary_leaf": leaves[0] if leaves else None,
        "primary_umbrella": umbrellas[0] if umbrellas else None,
        "sources": ["artist"],
    }


def genres_for_track(
    db_path: Path, track_id: str, *, artist_id: str | None = None
) -> dict:
    """Эффективные жанры трека: свои строки главнее, иначе `artist_genres`."""
    target = str(track_id or "").strip()
    if not target:
        return _empty_result()
    with connect(db_path) as conn:
        canonical = resolve_track_id(conn, target)
        rows = conn.execute(
            "SELECT kind, name, source, weight, is_primary FROM track_genres "
            "WHERE track_id = ?",
            (canonical,),
        ).fetchall()
        if rows:
            return _from_rows(rows)

        artist = _bare_artist(artist_id)
        if not artist:
            track_row = conn.execute(
                "SELECT artist_id FROM tracks WHERE id = ?", (canonical,)
            ).fetchone()
            if track_row is not None:
                artist = _bare_artist(track_row["artist_id"])
        if not artist:
            return _empty_result()
        artist_row = conn.execute(
            "SELECT genres FROM artist_genres WHERE artist_id = ?", (artist,)
        ).fetchone()
        if artist_row is None:
            return _empty_result()
        fallback = _decode_artist_genres(artist_row["genres"])
        return fallback or _empty_result()


def renormalize(db_path: Path) -> int:
    """Пересчитывает все `track_genres` из сохранённого сырья без сети."""
    with connect(db_path) as conn:
        track_ids = [
            str(row["track_id"])
            for row in conn.execute(
                "SELECT DISTINCT track_id FROM track_sources ORDER BY track_id"
            )
        ]
        for track_id in track_ids:
            _recompute(conn, track_id)
    return len(track_ids)


def effective_primary_genres(
    conn, track_ids: Iterable[str]
) -> dict[str, str]:
    """Пакетно: один primary-жанр трека для статистики.

    Свои строки `track_genres` главнее (primary leaf, иначе первый leaf/umbrella),
    если их нет — `artist_genres` артиста, иначе трека в ответе нет.
    Работает по готовому соединению: вызывающий (например, `stats.summary`)
    сам держит транзакцию и не должен открывать второе соединение.
    """
    requested = [str(item) for item in track_ids if str(item or "").strip()]
    unique_ids = list(dict.fromkeys(requested))
    if not unique_ids:
        return {}

    result: dict[str, str] = {}
    own_rows: dict[str, list] = {}
    for start in range(0, len(unique_ids), 400):
        chunk = unique_ids[start : start + 400]
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
            "SELECT track_id, kind, name, source, weight, is_primary "
            f"FROM track_genres WHERE track_id IN ({marks})",
            chunk,
        ).fetchall():
            own_rows.setdefault(str(row["track_id"]), []).append(row)

    missing: list[str] = []
    for track_id in unique_ids:
        rows = own_rows.get(track_id)
        if rows:
            data = _from_rows(rows)
            name = data.get("primary_leaf") or data.get("primary_umbrella")
            if name:
                result[track_id] = str(name)
                continue
        missing.append(track_id)

    if not missing:
        return result

    artists: dict[str, str] = {}
    for start in range(0, len(missing), 400):
        chunk = missing[start : start + 400]
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT id, artist_id FROM tracks WHERE id IN ({marks})", chunk
        ).fetchall():
            artist = _bare_artist(row["artist_id"])
            if artist:
                artists[str(row["id"])] = artist

    unique_artists = list(dict.fromkeys(artists.values()))
    artist_genres: dict[str, str] = {}
    for start in range(0, len(unique_artists), 400):
        chunk = unique_artists[start : start + 400]
        marks = ",".join("?" for _ in chunk)
        for row in conn.execute(
            f"SELECT artist_id, genres FROM artist_genres WHERE artist_id IN ({marks})",
            chunk,
        ).fetchall():
            data = _decode_artist_genres(row["genres"])
            if not data:
                continue
            name = data.get("primary_leaf") or data.get("primary_umbrella")
            if name:
                artist_genres[str(row["artist_id"])] = str(name)

    for track_id, artist in artists.items():
        name = artist_genres.get(artist)
        if name:
            result[track_id] = name
    return result


def own_genres_for_tracks(
    db_path: Path, track_ids: Iterable[str]
) -> dict[str, dict]:
    """Свои (не artist-fallback) жанры пакетом; ключ — запрошенный track_id.

    Нужна волне: одним запросом на пул/действия, без сети и без N+1. Alias'ы
    сводятся к канону, поэтому старый id находит жанры канона.
    """
    requested = [str(item) for item in track_ids if str(item or "").strip()]
    unique_ids = list(dict.fromkeys(requested))
    if not unique_ids:
        return {}
    with connect(db_path) as conn:
        canonical_by_request = {
            track_id: resolve_track_id(conn, track_id) for track_id in unique_ids
        }
        canonical_ids = list(dict.fromkeys(canonical_by_request.values()))
        rows_by_canonical: dict[str, list] = {}
        for start in range(0, len(canonical_ids), 400):
            chunk = canonical_ids[start : start + 400]
            marks = ",".join("?" for _ in chunk)
            rows = conn.execute(
                "SELECT track_id, kind, name, source, weight, is_primary "
                f"FROM track_genres WHERE track_id IN ({marks})",
                chunk,
            ).fetchall()
            for row in rows:
                rows_by_canonical.setdefault(str(row["track_id"]), []).append(row)
    result: dict[str, dict] = {}
    for track_id in unique_ids:
        rows = rows_by_canonical.get(canonical_by_request[track_id])
        if rows:
            result[track_id] = _from_rows(rows)
    return result


def tracks_with_tag(
    db_path: Path, kind: str, name: str, limit: int = 100
) -> list[str]:
    """Канонические id треков, у которых есть лист или зонтик `name`."""
    if kind not in _VALID_NAMES:
        raise ValueError(f"неизвестный вид жанра: {kind!r}")
    if name not in _VALID_NAMES[kind]:
        raise ValueError(f"неизвестный жанр: {name!r}")
    cap = max(0, int(limit))
    if cap == 0:
        return []
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT DISTINCT track_id FROM track_genres WHERE kind = ? AND name = ? "
            "ORDER BY track_id LIMIT ?",
            (kind, name, cap * 3),
        ).fetchall()
        out: list[str] = []
        for row in rows:
            canonical = resolve_track_id(conn, str(row["track_id"]))
            if canonical and canonical not in out:
                out.append(canonical)
            if len(out) >= cap:
                break
    return out


def available_leaves(
    db_path: Path, candidates: Iterable[str] | None = None
) -> set[str]:
    """Листья, по которым в каталоге есть хотя бы один трек.

    Чипы поджанров на Главной должны вести на звук, а не в пустую волну:
    учитываем только строки `track_genres` для треков из `tracks`.
    """
    allowed: set[str] | None = None
    if candidates is not None:
        allowed = {str(item) for item in candidates if str(item or "").strip()}
        if not allowed:
            return set()
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT DISTINCT tg.name FROM track_genres tg "
            "JOIN tracks t ON t.id = tg.track_id "
            "WHERE tg.kind = 'leaf'"
        ).fetchall()
    out = {str(row["name"]) for row in rows}
    if allowed is not None:
        out &= allowed
    return out


__all__ = [
    "STORED_SOURCES",
    "TRACK_GENRE_KINDS",
    "available_leaves",
    "effective_primary_genres",
    "evidence_from_meta",
    "genres_for_track",
    "merge_evidence",
    "own_genres_for_tracks",
    "renormalize",
    "sanitize_source_meta",
    "save_evidence",
    "tracks_with_tag",
]
