"""«Моя волна»: эвристика вместо рекомендательной модели.

Зачем без модели: на VPS 1 vCPU и ~1 ГБ RAM. Векторы, матрицы и «умный» ранкер
съели бы память и время, а объяснить пользователю, почему в волне оказался этот
трек, всё равно было бы нельзя. Поэтому волна — это предсказуемый конвейер:

1. семена — последние лайки и недавние прослушивания (артисты);
2. кандидаты — топ-треки семян и артистов, похожих на семена (Deezer related);
3. фильтры — убрать лайкнутое, недавно игранное и дубликаты;
4. ограничения — не больше двух треков на артиста, два подряд не ставим;
5. порядок — по кругу между артистами, начиная с семян.

Если истории нет (новый пользователь), семенем становится глобальный чарт — лучше
чужая музыка, чем пустой экран.

Сеть и база — в конце файла. Всё, что решает «какие треки и в каком порядке»,
живёт в чистых функциях: их видно в тестах целиком, без подмены HTTP.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Any, Iterable, Sequence

from . import catalog
from .db import connect
from .tracks import TrackCard, ensure_track

log = logging.getLogger("dmu.wave")

# Deezer про артиста отвечает медленно меняющимися данными: час кэша экономит
# и запросы, и терпение пользователя. Обычный TTL каталога (10 минут) для волны
# слишком короткий: каждый заход в волну дёргал бы десяток адресов.
WAVE_CACHE_TTL = 3600

# Семена. Три артиста — это уже 20 треков с учётом лимита на артиста.
MAX_SEEDS = 3
# Похожие артисты: с каждого семени не больше пяти, всего — не больше пяти.
RELATED_PER_SEED = 5
MAX_RELATED = 5
# Треков с артиста: больше двух — и волна превращается в альбом одного человека.
MAX_PER_ARTIST = 2
TOP_PER_ARTIST = 10
# Чарт — только добор, поэтому с запасом: половина отсеется фильтрами.
CHART_LIMIT = 50
# Окна истории: семена берём за месяц, а «недавно играл» — за две недели.
SEED_PLAY_DAYS = 30
RECENT_PLAY_DAYS = 14
# Дольше волне не нужно ничего: чистка идёт на старте сервиса, а не в запросе.
PLAYS_KEEP_DAYS = 180

DEFAULT_LIMIT = 20
MAX_LIMIT = 50

# Текст для «слишком часто»: код 50, как у «нет прав» — отдельный код рассказал
# бы клиенту, что именно он делает не так, а это уже подсказка для скрипта.
LIMIT_MESSAGE = "Слишком часто обновляешь волну, подожди пару минут"

# Ключ сравнения треков: артист + название без регистра и лишних пробелов.
TrackKey = tuple[str, str]


# --- чистые функции -------------------------------------------------------


def _norm(text: Any) -> str:
    """Нормализация для сравнения: регистр, двойные пробелы, ё/е не трогаем."""
    return " ".join(str(text or "").casefold().split())


def track_key(track: dict) -> TrackKey:
    """Ключ «этот же трек» для каталога и библиотеки.

    Сравниваем по артисту и названию, а не по id: у Deezer и у нашего трека
    идентификаторы разные (`3135556` против `tr_3135556`), а один и тот же трек
    приезжает из поиска, из топа артиста и из чарта — с разными полями.
    """
    return _norm(track.get("artist")), _norm(track.get("title"))


def deezer_artist_id(value: Any) -> str | None:
    """`ar_27` из библиотеки → `27` для Deezer. Всё прочее — None."""
    raw = str(value or "").strip()
    if raw.startswith("ar_"):
        raw = raw[3:]
    return raw if raw.isdigit() else None


def _field(row: Any, name: str) -> Any:
    """Поле строки SQLite или словаря: у `sqlite3.Row` нет `.get()`."""
    if isinstance(row, dict):
        return row.get(name)
    try:
        return row[name]
    except (IndexError, KeyError):
        return None


def history_seeds(
    liked: Iterable[dict],
    played: Iterable[dict],
    limit: int = MAX_SEEDS,
) -> list[dict]:
    """Семена из истории пользователя: сначала лайки, потом прослушивания.

    На входе строки с `artist_id`/`artist` (`at` — время события, порядок уже
    задан SQL). Один артист не должен занимать все семена: иначе волна пойдёт
    по кругу одного исполнителя.
    """
    seeds: list[dict] = []
    seen: set[str] = set()
    for rows, origin in ((liked, "like"), (played, "play")):
        for row in rows:
            artist_id = deezer_artist_id(_field(row, "artist_id"))
            if not artist_id or artist_id in seen:
                continue
            seen.add(artist_id)
            seeds.append(
                {"id": artist_id, "name": _field(row, "artist") or "", "from": origin}
            )
            if len(seeds) >= limit:
                return seeds
    return seeds


def interleave(buckets: Sequence[Sequence[dict]]) -> list[dict]:
    """Раскладывает треки по артистам так, чтобы один артист не шёл дважды.

    Round-robin по «очередям артистов»: первый трек каждого, потом второй. Порядок
    артистов — порядок появления в кандидатах, то есть семена впереди похожих.
    """
    queues = [list(bucket) for bucket in buckets if bucket]
    ordered: list[dict] = []
    while queues:
        rest: list[list[dict]] = []
        for queue in queues:
            ordered.append(queue.pop(0))
            if queue:
                rest.append(queue)
        queues = rest
    return ordered


def build_wave(
    candidates: Iterable[dict],
    limit: int = DEFAULT_LIMIT,
    *,
    liked_keys: Iterable[TrackKey] = (),
    played_keys: Iterable[TrackKey] = (),
    fallback: Iterable[dict] = (),
    max_per_artist: int = MAX_PER_ARTIST,
) -> list[dict]:
    """Фильтры, лимит на артиста и порядок. Без сети, базы и случайности.

    `candidates` — уже в порядке предпочтения (семя, похожие). `fallback` (чарт)
    проходит те же фильтры и встаёт в конец: он нужен только чтобы добрать
    до `limit`, а не чтобы подменить волну случайным списком.

    Лайкнутое и недавно игранное исключается по паре «артист + название»:
    волна, которая предлагает то, что человек только что слушал, — не волна.
    """
    excluded: set[TrackKey] = set(liked_keys) | set(played_keys)
    max_per_artist = max(1, max_per_artist)

    seen_ids: set[str] = set()
    counts: dict[str, int] = {}
    buckets: dict[str, list[dict]] = {}
    taken = 0

    for track in list(candidates) + list(fallback):
        if taken >= limit:
            break
        if not isinstance(track, dict):
            continue
        track_id = str(track.get("id") or "")
        artist = _norm(track.get("artist_id") or track.get("artist"))
        key = track_key(track)
        if not track_id or not key[1] or not artist:
            continue
        if track_id in seen_ids or key in excluded:
            continue
        if counts.get(artist, 0) >= max_per_artist:
            continue

        seen_ids.add(track_id)
        excluded.add(key)
        counts[artist] = counts.get(artist, 0) + 1
        buckets.setdefault(artist, []).append(track)
        taken += 1

    return interleave(list(buckets.values()))[:limit]


def to_song(track: dict) -> dict:
    """Карточка каталога → Subsonic `Child`.

    Идентификаторы с теми же префиксами, что пишет `api._save_wanted`
    (`tr_<deezer id>`): лайк из похожих треков попадёт в тот же трек библиотеки,
    а не создаст второй.
    """
    album_id = track.get("album_id") or ""
    artist_id = track.get("artist_id") or ""
    return {
        "id": f"tr_{track.get('id')}",
        "parent": f"al_{album_id}" if album_id else None,
        "isDir": False,
        "title": track.get("title"),
        "album": track.get("album"),
        "artist": track.get("artist"),
        "duration": track.get("duration"),
        "suffix": "mp3",
        "contentType": "audio/mpeg",
        "coverArt": track.get("cover"),
        "albumId": f"al_{album_id}" if album_id else None,
        "artistId": f"ar_{artist_id}" if artist_id else None,
        "type": "music",
        "isVideo": False,
        # Лайкнутые треки в волну не попадают, поэтому звёздочки тут не бывает.
        "starred": None,
    }


# --- каталог и история ----------------------------------------------------


def _card(track: dict) -> TrackCard | None:
    """Карточка Deezer → `TrackCard`. Нечисловой id — не наш трек, пропускаем."""
    deezer_id = str(track.get("id") or "")
    title = track.get("title") or ""
    if not deezer_id.isdigit() or not title:
        return None
    return TrackCard(
        id=deezer_id,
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


def persist_tracks(db_path, tracks: Iterable[dict]) -> int:
    """Заводит треки волны в каталог — одной транзакцией на всю волну.

    Без этого волна неиграбельна и ничему не учится: `/rest/stream` и
    `scrobble` ищут трек в таблице `tracks`, а карточки Deezer туда попадали
    только через поиск или лайк. Цена по отдельности — около 15 мс на трек
    (коммит на медленном диске), поэтому все карточки идут в одном соединении
    и одном коммите: у 30 треков это один fsync, а не тридцать.

    Сбой базы не должен лишать человека музыки: возвращаем сколько завели, а
    причину пишем в лог — клиент всё равно получит список песен.
    """
    saved = 0
    try:
        with connect(db_path) as conn:
            for track in tracks:
                card = _card(track)
                if card is None:
                    continue
                try:
                    ensure_track(conn, card)
                except sqlite3.Error as exc:  # один кривой трек не рушит волну
                    log.warning("волна: трек %s не заведён: %s", card.id, type(exc).__name__)
                    continue
                saved += 1
    except sqlite3.Error as exc:
        log.warning("волна: каталог не обновлён: %s", type(exc).__name__)
    return saved


def prune_plays(db_path, keep_days: int = PLAYS_KEEP_DAYS) -> int:
    """Выкидывает прослушивания старше окна волны.

    `plays` растёт на две строки за каждый трек, а волне нужны только 30 и 14
    дней. Чистим на старте сервиса, а не в запросе: так редкая запись не
    конкурирует с чтением истории и не требует отдельного таймера.
    """
    with connect(db_path) as conn:
        cursor = conn.execute(
            "DELETE FROM plays WHERE played_at < datetime('now', ?)",
            (f"-{max(1, int(keep_days))} days",),
        )
        return cursor.rowcount or 0


# --- история пользователя -------------------------------------------------


def _keys(rows: Iterable[sqlite3.Row]) -> set[TrackKey]:
    return {track_key({"artist": row["artist"], "title": row["title"]}) for row in rows}


def read_history(db_path, user_id: str) -> dict:
    """Семена и «что исключить» одним заходом в базу.

    Отдельные выборки, потому что окна разные: семена — месяц прослушиваний,
    исключения — две недели. Лайки исключаем целиком: их и так видно в «Моих
    лайках», предлагать их в волне бессмысленно.
    """
    with connect(db_path) as conn:
        liked_seeds = conn.execute(
            """
            SELECT t.artist_id, ar.name AS artist, l.created_at AS at
              FROM likes l
              JOIN tracks t ON t.id = l.track_id
              LEFT JOIN artists ar ON ar.id = t.artist_id
             WHERE l.user_id = ?
             ORDER BY l.created_at DESC
             LIMIT 20
            """,
            (user_id,),
        ).fetchall()
        played_seeds = conn.execute(
            """
            SELECT t.artist_id, ar.name AS artist, MAX(p.played_at) AS at
              FROM plays p
              JOIN tracks t ON t.id = p.track_id
              LEFT JOIN artists ar ON ar.id = t.artist_id
             WHERE p.user_id = ? AND p.played_at > datetime('now', ?)
             GROUP BY t.artist_id
             ORDER BY at DESC
             LIMIT 20
            """,
            (user_id, f"-{SEED_PLAY_DAYS} days"),
        ).fetchall()
        liked_tracks = conn.execute(
            """
            SELECT ar.name AS artist, t.title AS title
              FROM likes l
              JOIN tracks t ON t.id = l.track_id
              LEFT JOIN artists ar ON ar.id = t.artist_id
             WHERE l.user_id = ?
            """,
            (user_id,),
        ).fetchall()
        played_tracks = conn.execute(
            """
            SELECT ar.name AS artist, t.title AS title
              FROM plays p
              JOIN tracks t ON t.id = p.track_id
              LEFT JOIN artists ar ON ar.id = t.artist_id
             WHERE p.user_id = ? AND p.played_at > datetime('now', ?)
             GROUP BY t.id
            """,
            (user_id, f"-{RECENT_PLAY_DAYS} days"),
        ).fetchall()

    return {
        "liked_seeds": liked_seeds,
        "played_seeds": played_seeds,
        "liked_keys": _keys(liked_tracks),
        "played_keys": _keys(played_tracks),
    }


# --- Deezer ---------------------------------------------------------------


async def _related(db_path, artist_id: str, limit: int = RELATED_PER_SEED) -> list[str]:
    payload = await catalog.deezer(
        f"/artist/{artist_id}/related", {"limit": limit}, db_path, ttl=WAVE_CACHE_TTL
    )
    found: list[str] = []
    for item in payload.get("data") or []:
        if not isinstance(item, dict):
            continue
        related = str(item.get("id") or "")
        if related.isdigit() and related != artist_id:
            found.append(related)
    return found


async def _top(db_path, artist_id: str, limit: int = TOP_PER_ARTIST) -> list[dict]:
    payload = await catalog.deezer(
        f"/artist/{artist_id}/top", {"limit": limit}, db_path, ttl=WAVE_CACHE_TTL
    )
    return [item for item in payload.get("data") or [] if isinstance(item, dict)]


async def _chart(db_path, limit: int = CHART_LIMIT) -> list[dict]:
    payload = await catalog.deezer(
        "/chart/0/tracks", {"limit": limit}, db_path, ttl=WAVE_CACHE_TTL
    )
    return [item for item in payload.get("data") or [] if isinstance(item, dict)]


def _tracks(raw: Iterable[dict], origin: str) -> list[dict]:
    items = []
    for item in raw:
        track = catalog.track_item(item)
        track["origin"] = origin
        items.append(track)
    return items


async def _gather(calls: Sequence[Any]) -> tuple[list[Any | None], list[Exception]]:
    """Параллельные запросы к Deezer: один упавший не должен ронять всю волну.

    Ответы возвращаются в том же порядке, что и запросы, с `None` на месте
    упавших: иначе один сбой сдвинул бы соответствие «артист → его треки» и
    похожие треки записались бы как семена.
    """
    results = await asyncio.gather(*calls, return_exceptions=True)
    values: list[Any | None] = []
    errors: list[Exception] = []
    for result in results:
        if isinstance(result, BaseException):
            errors.append(result if isinstance(result, Exception) else Exception(str(result)))
            values.append(None)
        else:
            values.append(result)
    return values, errors


async def wave_for_user(
    db_path,
    user_id: str,
    limit: int = DEFAULT_LIMIT,
    *,
    seed_artist: str | None = None,
) -> dict:
    """Собирает волну для пользователя. Ошибка каталога — исключение, не пустота.

    Пустой список неотличим от «ничего не нашлось», а клиенту нужно знать, что
    Deezer не ответил: иначе он покажет «волна кончилась» вместо «попробуй позже».
    """
    limit = max(1, min(int(limit), MAX_LIMIT))
    history = read_history(db_path, user_id)
    seeds = history_seeds(history["liked_seeds"], history["played_seeds"])

    anchor = deezer_artist_id(seed_artist)
    if anchor:
        seeds = [{"id": anchor, "name": "", "from": "request"}] + [
            seed for seed in seeds if seed["id"] != anchor
        ]
        seeds = seeds[:MAX_SEEDS]

    # Режим отвечает на вопрос «откуда волна»: от конкретного артиста, от истории
    # или от чарта. Клиент показывает это человеку одной строкой.
    mode = "artist" if anchor else ("history" if seeds else "chart")

    candidate_tracks: list[dict] = []
    chart_tracks: list[dict] = []
    errors: list[Exception] = []

    if seeds:
        seed_ids = [seed["id"] for seed in seeds]
        related_lists, related_errors = await _gather(
            [_related(db_path, artist_id) for artist_id in seed_ids]
        )
        errors += related_errors

        related_ids: list[str] = []
        for found in related_lists:
            for artist_id in found or []:
                if artist_id not in related_ids and artist_id not in seed_ids:
                    related_ids.append(artist_id)
        related_ids = related_ids[:MAX_RELATED]

        artist_ids = seed_ids + related_ids
        tops, top_errors = await _gather([_top(db_path, artist_id) for artist_id in artist_ids])
        errors += top_errors

        # Порядок кандидатов — «сначала семя, потом похожие», как обещает волна.
        # `origin` в карточке говорит клиенту, откуда трек взялся.
        for artist_id, raw in zip(artist_ids, tops):
            if not raw:
                continue
            origin = "seed" if artist_id in seed_ids else "similar"
            candidate_tracks += _tracks(raw, origin)

    tracks = build_wave(
        candidate_tracks,
        limit,
        liked_keys=history["liked_keys"],
        played_keys=history["played_keys"],
    )

    if len(tracks) < limit:
        try:
            chart_tracks = _tracks(await _chart(db_path), "chart")
        except catalog.CatalogError as exc:
            errors.append(exc)
            chart_tracks = []
        if chart_tracks:
            tracks = build_wave(
                candidate_tracks,
                limit,
                liked_keys=history["liked_keys"],
                played_keys=history["played_keys"],
                fallback=chart_tracks,
            )

    if not tracks and errors:
        # Честная ошибка вместо пустого ответа: «Deezer недоступен» — это не «музыки нет».
        raise catalog.CatalogError(str(errors[0]))

    return {
        "tracks": tracks,
        "limit": limit,
        "seed": {
            "mode": mode,
            "artists": [{"id": seed["id"], "name": seed["name"], "from": seed["from"]} for seed in seeds],
            "chart_used": any(track.get("origin") == "chart" for track in tracks),
        },
    }


__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "MAX_PER_ARTIST",
    "PLAYS_KEEP_DAYS",
    "WAVE_CACHE_TTL",
    "build_wave",
    "deezer_artist_id",
    "history_seeds",
    "interleave",
    "persist_tracks",
    "prune_plays",
    "read_history",
    "to_song",
    "track_key",
    "wave_for_user",
]
