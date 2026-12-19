"""Личная библиотека: альбомы и артисты только из лайкнутых треков.

Каталог `tracks`/`albums`/`artists` — общая свалка всего, что сервер когда-либо
видел (поиск, волны, импорт). «Библиотека» же принадлежит пользователю: это его
лайки. Дубли изданий (ремастер, deluxe) схлопываются на чтение по нормализованному
ключу «артист + ядро названия альбома»; в базе ничего не переписывается.
"""

from __future__ import annotations

import random
import re
from pathlib import Path

from . import catalog
from .charts import msk_date
from .db import connect

AlbumKey = tuple[str, tuple[str, ...]]
_PARENS = re.compile(r"[\(\{\[][^\)\}\]]*[\)\}\]]")
_EDITION_TAIL = re.compile(
    r"^(?:"
    r"deluxe|expanded|bonus|anniversary|edition|remaster(?:ed)?|reissue|"
    r"special|collector'?s?|super|version|remix(?:es)?|"
    r"instrumentals?|cappellas?|live|acoustic|unplugged|mono|stereo|"
    r"a|an|the|and|of|[0-9]+(?:st|nd|rd|th)"
    r")$",
    re.IGNORECASE,
)


def _core_title_tokens(album: object) -> list[str]:
    """Ядро названия альбома: без скобок и хвостов-изданий, но с номерами частей.

    `catalog.latin_hint` + `catalog._words` режут и голые цифры (для «20th
    Anniversary»); здесь «Album 2» и «Album 3» — разные альбомы, поэтому
    цифры-номера сохраняем, а режем только слова изданий и порядковые числительные.
    """
    text = catalog.latin_hint(str(album or "").lower())
    words = catalog._words(_PARENS.sub(" ", text))
    while len(words) > 1 and _EDITION_TAIL.match(words[-1]):
        words.pop()
    return words


def _norm_text(text: object) -> str:
    raw = str(text or "")
    # Кириллица и её латинская запись — один и тот же альбом («200 По Встречной»
    # и «200 Po Vstrechnoy»): сравниваем нормализованные слова после подсказки.
    words = catalog._words(catalog.latin_hint(raw.lower()))
    if not words:
        words = catalog._words(raw)
    return " ".join(words) if words else raw.casefold().strip()


def album_group_key(artist: object, album: object) -> AlbumKey:
    """Ключ схлопывания изданий: нормализованный артист + ядро названия альбома."""
    artist_key = _norm_text(artist)
    tokens = _core_title_tokens(album)
    if not tokens:
        tokens = [str(album or "").casefold().strip()]
    return artist_key, tuple(sorted(tokens))


def _phrase(db_path: Path, user_id: str) -> list[dict]:
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT al.id AS id, al.name AS name, al.year AS year,
                   al.artist_id AS artist_id, ar.name AS artist_name,
                   al.created_at AS created_at,
                   COUNT(DISTINCT l.track_id) AS liked_count,
                   MAX(l.created_at) AS last_like,
                   (SELECT COUNT(*) FROM tracks t2 WHERE t2.album_id = al.id) AS song_count,
                   (SELECT COALESCE(SUM(t2.duration), 0) FROM tracks t2
                     WHERE t2.album_id = al.id) AS total_duration
              FROM likes l
              JOIN tracks t ON t.id = l.track_id
              JOIN albums al ON al.id = t.album_id
              LEFT JOIN artists ar ON ar.id = al.artist_id
             WHERE l.user_id = ? AND t.album_id IS NOT NULL
             GROUP BY al.id
            """,
            (user_id,),
        ).fetchall()
    albums: list[dict] = []
    for row in rows:
        albums.append(
            {
                "id": row["id"],
                "name": row["name"],
                "year": row["year"],
                "artist_id": row["artist_id"],
                "artist_name": row["artist_name"],
                "created_at": row["created_at"] or "",
                "liked_count": int(row["liked_count"] or 0),
                "last_like": row["last_like"] or "",
                "song_count": int(row["song_count"] or 0),
                "total_duration": int(row["total_duration"] or 0),
            }
        )
    return albums


def personal_albums(
    db_path: Path,
    user_id: str,
    *,
    sort: str = "newest",
    size: int = 50,
    offset: int = 0,
    day: str | None = None,
) -> list[dict]:
    """Альбомы, где есть лайкнутый трек пользователя, без дублей изданий."""
    raw = _phrase(db_path, user_id)
    groups: dict[AlbumKey, dict] = {}
    for album in raw:
        key = album_group_key(album["artist_name"], album["name"])
        current = groups.get(key)
        if current is None:
            groups[key] = dict(album)
            continue
        # Последний лайк — максимум по всей группе изданий, а не только у представителя.
        latest_like = max(current["last_like"], album["last_like"])
        # Representative: больше лайкнутых треков, затем больше треков,
        # затем свежее, затем детерминированный id.
        candidate_rank = (
            album["liked_count"],
            album["song_count"],
            album["created_at"],
            album["id"],
        )
        current_rank = (
            current["liked_count"],
            current["song_count"],
            current["created_at"],
            current["id"],
        )
        chosen = album if candidate_rank > current_rank else current
        merged = dict(chosen)
        merged["last_like"] = latest_like
        groups[key] = merged

    items = list(groups.values())
    if sort in ("newest", "recent"):
        items.sort(key=lambda a: (a["last_like"], a["created_at"], a["id"]), reverse=True)
    elif sort == "alphabeticalByArtist":
        items.sort(
            key=lambda a: (
                _norm_text(a["artist_name"]),
                _norm_text(a["name"]),
                a["id"],
            )
        )
    elif sort == "random":
        # Один и тот же порядок в течение дня МСК (иначе экран менял бы местами
        # альбомы на каждый заход).
        day = day or msk_date()
        rng = random.Random(f"{user_id}|{day}")
        rng.shuffle(items)
    else:  # alphabeticalByName и всё неизвестное — по названию
        items.sort(key=lambda a: (_norm_text(a["name"]), a["id"]))

    start = max(0, int(offset))
    limit = max(1, int(size))
    page = items[start : start + limit]
    return [
        {
            "id": album["id"],
            "name": album["name"],
            "artist": album["artist_name"],
            "artistId": album["artist_id"],
            "coverArt": album["id"],
            "songCount": album["song_count"],
            "duration": album["total_duration"],
            "created": album["created_at"] or None,
            "year": album["year"],
        }
        for album in page
    ]


def personal_artists(db_path: Path, user_id: str) -> list[dict]:
    """Артисты с хотя бы одним лайкнутым треком и их дедуплицированные альбомы."""
    with connect(db_path) as conn:
        artists_rows = conn.execute(
            """
            SELECT a.id AS id, a.name AS name,
                   COALESCE(
                       a.cover_art,
                       (SELECT al2.cover_art FROM albums al2
                         WHERE al2.artist_id = a.id AND al2.cover_art IS NOT NULL
                         ORDER BY al2.created_at DESC LIMIT 1)
                   ) AS cover_art
              FROM artists a
             WHERE EXISTS (
                   SELECT 1
                     FROM likes l
                     JOIN tracks t ON t.id = l.track_id
                    WHERE l.user_id = ? AND t.artist_id = a.id
             )
             ORDER BY a.name COLLATE NOCASE, a.id
            """,
            (user_id,),
        ).fetchall()
        album_rows = conn.execute(
            """
            SELECT t.artist_id AS artist_id, al.id AS album_id, al.name AS album_name
              FROM likes l
              JOIN tracks t ON t.id = l.track_id
              JOIN albums al ON al.id = t.album_id
             WHERE l.user_id = ? AND t.artist_id IS NOT NULL
             GROUP BY t.artist_id, al.id
            """,
            (user_id,),
        ).fetchall()

    albums_by_artist: dict[str, dict[AlbumKey, str]] = {}
    for row in album_rows:
        artist_id = row["artist_id"]
        bucket = albums_by_artist.setdefault(artist_id, {})
        key = album_group_key("", row["album_name"])
        bucket.setdefault(key, row["album_id"])
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "cover_art": row["cover_art"],
            "album_count": len(albums_by_artist.get(row["id"], {})),
        }
        for row in artists_rows
    ]
