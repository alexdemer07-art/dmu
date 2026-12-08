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
import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from . import artist_prefs, catalog, history, listenbrainz, recommend
from .db import connect
from .history import bare_artist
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
# Сколько свежих альбомов смотреть у артиста из лайков: его новые треки должны
# попадать в волну, иначе любимый артист в предложке навсегда застывает в старом.
NEW_RELEASES_PER_SEED = 3
# Скольких любимых артистов проверяем на новинки: три — это 3 запроса альбомов
# и до 6 запросов треков, всё кэшируется на час.
MAX_FRESH_ARTISTS = 5
# «Забытое любимое»: сколько дней тишины считаем забытым и какая доля волны.
REDISCOVER_AGE_DAYS = 30
REDISCOVER_SHARE = 0.15
# Не больше половины волны одним жанром: иначе «волна» — это один плейлист.
MAX_TAG_SHARE = 0.5
# Треков с артиста: больше двух — и волна превращается в альбом одного человека.
MAX_PER_ARTIST = 2
# Радио артиста: его самого можно больше, иначе от «Сектора Газа» остаются два
# трека и пятнадцать соседей — человек жал «Радио», а не «микс похожего».
ARTIST_RADIO_PER_ARTIST = 5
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

# Насколько трек самого семени сильнее соседа при равном вкусе. Число маленькое:
# оно решает только ничьи, а не подменяет профиль.
SEED_BONUS = 0.5
# Свежий релиз любимого артиста чуть сильнее соседа, но слабее самого семени.
NEW_BONUS = 0.6
# «Чаще этого артиста»: заметно выше соседей, ниже явного запроса (SEED_BONUS).
MORE_ARTIST_BONUS = 0.8

# Текст для «слишком часто»: код 50, как у «нет прав» — отдельный код рассказал
# бы клиенту, что именно он делает не так, а это уже подсказка для скрипта.
LIMIT_MESSAGE = "Слишком часто обновляешь волну, подожди пару минут"

# Ключ сравнения треков: артист + название без регистра и лишних пробелов.
TrackKey = tuple[str, str]


# --- чистые функции -------------------------------------------------------


def rediscover_tracks(db_path, user_id: str, limit: int, now=None) -> list[dict]:
    """Треки, которые человек дослушивал, но давно не слушал — «забытое любимое».

    Чистый SQL по `listens`: берём то, что хотя бы раз доиграно до конца (или
    почти), и не звучало `REDISCOVER_AGE_DAYS` дней. Это самый дешёвый способ
    дать волне «о, я это любил» без всякой модели.
    """
    if limit <= 0:
        return []
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT t.id AS id, t.title AS title, t.duration AS duration,
                   ar.name AS artist, ar.id AS artist_id,
                   al.name AS album, al.id AS album_id, al.cover_art AS cover,
                   MAX(l.played_at) AS last_play,
                   COUNT(*) AS plays,
                   SUM(
                       CASE WHEN l.completed = 1
                             OR (t.duration > 0 AND l.seconds >= t.duration * 0.8)
                            THEN 1 ELSE 0 END
                   ) AS full_plays
              FROM listens l
              JOIN tracks t ON t.id = l.track_id
              JOIN artists ar ON ar.id = t.artist_id
              LEFT JOIN albums al ON al.id = t.album_id
             WHERE l.user_id = ?
               AND t.artist_id IS NOT NULL
             GROUP BY t.id
            HAVING last_play < datetime('now', ?)
               AND full_plays >= 1
             ORDER BY full_plays DESC, plays DESC, last_play DESC
             LIMIT ?
            """,
            (user_id, f"-{REDISCOVER_AGE_DAYS} days", max(1, limit)),
        ).fetchall()

    items: list[dict] = []
    for row in rows:
        raw_id = str(row["id"] or "")
        if raw_id.startswith("tr_"):
            raw_id = raw_id[3:]
        if not raw_id.isdigit():
            continue
        items.append(
            {
                "id": raw_id,
                "title": row["title"],
                "artist": row["artist"],
                "artist_id": bare_artist(row["artist_id"]),
                "album": row["album"],
                "album_id": str(row["album_id"] or "").removeprefix("al_"),
                "duration": row["duration"],
                "cover": row["cover"],
                "explicit": False,
                "preview": None,
                "source": "deezer",
                "origin": "rediscover",
            }
        )
    return items


def spread(main: list[dict], extra: list[dict], limit: int) -> list[dict]:
    """Вставляет `extra` в `main` равномерно, а не пачкой в конец.

    «Забытое любимое» одним блоком подряд выглядит как отдельный плейлист;
    по одному треку каждые несколько позиций — как часть волны.
    """
    if not extra or not main:
        return (main + extra)[:limit]
    result: list[dict] = []
    step = max(1, len(main) // (len(extra) + 1))
    source = list(extra)
    for index, track in enumerate(main):
        if index and index % step == 0 and source:
            result.append(source.pop(0))
        result.append(track)
    result.extend(source)
    return result[:limit]


def cap_by_tag(
    tracks: list[dict],
    tags_by_artist: dict[str, list[str]],
    limit: int,
    share: float = MAX_TAG_SHARE,
) -> list[dict]:
    """Не больше `share` треков одного главного жанра.

    Без этого волна по одному жанру набирает его же на 80%: у нас теги уже
    посчитаны, а порядок их не учитывал. «Лишние» не выбрасываются, а уходят
    в конец — если других жанров не хватило, лучше добор, чем дырка.
    """
    cap = max(2, round(limit * share))
    counts: dict[str, int] = {}
    kept: list[dict] = []
    later: list[dict] = []
    for track in tracks:
        tags = tags_by_artist.get(str(track.get("artist_id") or "")) or []
        primary = tags[0] if tags else None
        if primary and counts.get(primary, 0) >= cap:
            later.append(track)
            continue
        if primary:
            counts[primary] = counts.get(primary, 0) + 1
        kept.append(track)
    return (kept + later)[:limit]


def _norm(text: Any) -> str:
    """Нормализация для сравнения: регистр, двойные пробелы, ё/е не трогаем."""
    return " ".join(str(text or "").casefold().split())


# Пометки версий в скобках: для человека «Song» и «Song (Remastered 2011)» —
# один трек, а волна с двумя версиями подряд выглядит сломанной.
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


def _norm_title(text: Any) -> str:
    """Название без пометок версий, для дедупа волны."""
    title = VERSION_MARKERS.sub(" ", str(text or ""))
    title = VERSION_SUFFIX.sub("", title)
    return _norm(title)


def track_key(track: dict) -> TrackKey:
    """Ключ «этот же трек» для каталога и библиотеки.

    Сравниваем по артисту и названию, а не по id: у Deezer и у нашего трека
    идентификаторы разные (`3135556` против `tr_3135556`), а один и тот же трек
    приезжает из поиска, из топа артиста и из чарта — с разными полями.

    Название нормализуется: «Song», «Song (Remastered 2011)» и «Song - Radio Edit»
    для человека один трек, а волна с двумя его версиями подряд выглядит сломанной.
    """
    return _norm(track.get("artist")), _norm_title(track.get("title"))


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
        # Семена из журнала, а не из `plays`: в журнале есть честные секунды, и
        # скип на пятой секунде там не притворяется прослушиванием.
        played_seeds = conn.execute(
            """
            SELECT t.artist_id, ar.name AS artist, MAX(l.played_at) AS at
              FROM listens l
              JOIN tracks t ON t.id = l.track_id
              LEFT JOIN artists ar ON ar.id = t.artist_id
             WHERE l.user_id = ?
               AND l.played_at > datetime('now', ?)
               AND l.completed = 1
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
        # Исключаем всё, что звучало за две недели: и по старому `plays`, и по
        # новому журналу. Старые строки `plays` никуда не делись, а у веба
        # записей в `plays` нет вовсе.
        played_tracks = conn.execute(
            """
            SELECT ar.name AS artist, t.title AS title
              FROM listens l
              JOIN tracks t ON t.id = l.track_id
              LEFT JOIN artists ar ON ar.id = t.artist_id
             WHERE l.user_id = ? AND l.played_at > datetime('now', ?)
             GROUP BY t.id
            UNION
            SELECT ar.name AS artist, t.title AS title
              FROM plays p
              JOIN tracks t ON t.id = p.track_id
              LEFT JOIN artists ar ON ar.id = t.artist_id
             WHERE p.user_id = ? AND p.played_at > datetime('now', ?)
             GROUP BY t.id
            """,
            (
                user_id,
                f"-{RECENT_PLAY_DAYS} days",
                user_id,
                f"-{RECENT_PLAY_DAYS} days",
            ),
        ).fetchall()

        # «Знакомое» — не «нравится», а «уже встречался»: лайки и артисты,
        # которых слушали за три месяца. По этому признаку волна держит 40/60.
        familiar = conn.execute(
            """
            SELECT t.artist_id AS artist_id FROM likes l
              JOIN tracks t ON t.id = l.track_id WHERE l.user_id = ?
            UNION
            SELECT t.artist_id AS artist_id FROM listens l
              JOIN tracks t ON t.id = l.track_id
             WHERE l.user_id = ? AND l.played_at > datetime('now', '-90 days')
            UNION
            SELECT t.artist_id AS artist_id FROM plays p
              JOIN tracks t ON t.id = p.track_id
             WHERE p.user_id = ? AND p.played_at > datetime('now', '-90 days')
            """,
            (user_id, user_id, user_id),
        ).fetchall()

    return {
        "liked_seeds": liked_seeds,
        "played_seeds": played_seeds,
        "liked_keys": _keys(liked_tracks),
        "played_keys": _keys(played_tracks),
        "familiar_artists": {
            row["artist_id"] for row in familiar if row["artist_id"]
        },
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


async def _fresh_albums(db_path, artist_id: str, limit: int = NEW_RELEASES_PER_SEED) -> list[dict]:
    """Последние релизы артиста, свежие сверху. Ответ без даты не считается новым."""
    payload = await catalog.deezer(
        f"/artist/{artist_id}/albums", {"limit": 8}, db_path, ttl=WAVE_CACHE_TTL
    )
    rows = [item for item in payload.get("data") or [] if isinstance(item, dict) and item.get("id")]
    rows = [item for item in rows if item.get("release_date")]
    rows.sort(key=lambda item: str(item.get("release_date")), reverse=True)
    return rows[:limit]


async def _album_tracks(db_path, album: dict) -> list[dict]:
    """Треки альбома в формате карточки: `/album/{id}/tracks` не несёт сам альбом."""
    album_id = str(album.get("id"))
    payload = await catalog.deezer(
        f"/album/{album_id}/tracks", {"limit": 12}, db_path, ttl=WAVE_CACHE_TTL
    )
    album_ref = {
        "id": album_id,
        "title": album.get("title"),
        "cover": album.get("cover"),
        "cover_medium": album.get("cover_medium"),
        "cover_big": album.get("cover_big"),
        "cover_xl": album.get("cover_xl"),
    }
    out: list[dict] = []
    for raw in payload.get("data") or []:
        if not isinstance(raw, dict):
            continue
        track = dict(raw)
        track["album"] = album_ref
        out.append(track)
    return out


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


# --- вкус, сессия и кандидаты ---------------------------------------------


def _tags_by_artist(db_path) -> dict[str, list[str]]:
    """Метки жанров одним заходом: 230 артистов — это мелочь для памяти."""
    with connect(db_path) as conn:
        rows = conn.execute("SELECT artist_id, tags FROM artist_tags").fetchall()

    found: dict[str, list[str]] = {}
    for row in rows:
        artist_id = bare_artist(row["artist_id"])
        try:
            data = json.loads(row["tags"])
        except (TypeError, ValueError):
            continue
        if isinstance(data, list):
            found[artist_id] = [str(name) for name in data]
    return found


def _actions(db_path, user_id: str, moment) -> list[dict]:
    """Всё, что человек сделал: прослушивания из журнала плюс лайки."""
    return history.read_actions(db_path, user_id, now=moment) + history.likes_as_actions(
        db_path, user_id, now=moment
    )


def _session_state(db_path, user_id: str, moment) -> dict:
    """Живая сессия из журнала за четыре часа. Не хранится — выводится.

    Хранить её в таблице значило бы писать на каждый скробл и расходиться с
    телефоном. Десятки строк за вечер пересчитываются бесплатно.
    """
    recent = [
        action
        for action in history.read_actions(db_path, user_id, now=moment, days=1)
        if action["age_days"] <= recommend.SESSION_HOURS / 24
    ]
    recent.reverse()  # журнал отдаёт свежие первыми, а события идут по порядку

    state = recommend.new_session(moment)
    for action in recent:
        state, _ = recommend.apply_event(state, action, moment)
    return state


def _artist_name(db_path, artist_id: str) -> str:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT name FROM artists WHERE id = ?", (f"ar_{artist_id}",)
        ).fetchone()
    return str(row["name"]) if row is not None and row["name"] else ""


def _artist_of_track(db_path, track_id: str) -> str | None:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT artist_id FROM tracks WHERE id = ?", (track_id,)
        ).fetchone()
    return bare_artist(row["artist_id"]) if row is not None else None


def _seed_rows(db_path, seed_artist, taste, session, history_data) -> list[dict]:
    """Кого считаем семенами: якорь вечера, явный запрос, потом верх вкуса."""
    liked = {bare_artist(row["artist_id"]) for row in history_data["liked_seeds"]}
    requested = deezer_artist_id(seed_artist)

    ordered: list[str] = []
    anchor = _artist_of_track(db_path, session["anchor"]) if session.get("anchor") else None
    if anchor:
        ordered.append(anchor)
    if requested:
        ordered.append(requested)
    for artist_id, weight in sorted(
        (taste.get("artists") or {}).items(), key=lambda pair: -float(pair[1])
    ):
        if float(weight) > 0:
            ordered.append(artist_id)

    seeds: list[dict] = []
    seen: set[str] = set()
    for artist_id in ordered:
        if not artist_id or artist_id in seen:
            continue
        seen.add(artist_id)
        seeds.append(
            {
                "id": artist_id,
                "name": _artist_name(db_path, artist_id),
                "from": "request"
                if artist_id == requested
                else ("like" if artist_id in liked else "play"),
            }
        )
        if len(seeds) >= MAX_SEEDS:
            break
    return seeds


async def _similar_artists(db_path, name: str) -> list[dict]:
    """Чужая похожесть. Отдельная функция — чтобы тесты подменяли её, а не сеть."""
    return await listenbrainz.similar_artists(db_path, name, MAX_RELATED)


async def _deezer_artist(db_path, name: str) -> str | None:
    """Имя из ListenBrainz → артист Deezer. Только точное совпадение имени.

    ListenBrainz отвечает именами, а топы треков живут в Deezer. Подставлять
    «первое похожее» нельзя: два разных «Кино» — это чужая музыка в волне.
    """
    if not name:
        return None
    try:
        payload = await catalog.deezer(
            "/search/artist", {"q": name, "limit": 1}, db_path, ttl=WAVE_CACHE_TTL
        )
    except catalog.CatalogError:
        return None

    data = payload.get("data") or []
    if not data or not isinstance(data[0], dict):
        return None
    best = data[0]
    if _norm(best.get("name")) != _norm(name):
        return None
    value = str(best.get("id") or "")
    return value if value.isdigit() else None


def _disliked_tracks(db_path, user_id: str) -> set[str]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT track_id FROM dislikes WHERE user_id = ?", (user_id,)
        ).fetchall()
    return {str(row["track_id"]) for row in rows}


def _keep(candidates, history_data, disliked: set[str], muted: set[str] = frozenset()) -> list[dict]:
    """Убирает лайкнутое, недавно звучавшее, запрещённое и заглушённых артистов."""
    excluded = set(history_data["liked_keys"]) | set(history_data["played_keys"])
    kept = []
    for item in candidates:
        if f"tr_{item.get('id')}" in disliked:
            continue
        # «Не играть этого артиста» из меню трека — жёсткий запрет, как дизлайк.
        if muted and deezer_artist_id(item.get("artist_id")) in muted:
            continue
        if track_key(item) in excluded:
            continue
        kept.append(item)
    return kept


async def _candidates(
    db_path,
    seeds: list[dict],
    errors: list[Exception],
    liked_artist_ids: Sequence[str] = (),
) -> list[dict]:
    """Семена и их соседи → треки. ListenBrainz первый, Deezer добирает."""
    if not seeds:
        return []

    seed_ids = [seed["id"] for seed in seeds]
    related_ids: list[str] = []

    names = [seed["name"] for seed in seeds if seed["name"]]
    similar, similar_errors = await _gather(
        [_similar_artists(db_path, name) for name in names]
    )
    errors += similar_errors

    neighbour_names: list[str] = []
    for items in similar:
        for item in items or []:
            name = str(item.get("name") or "")
            if name and name not in neighbour_names:
                neighbour_names.append(name)

    mapped, mapped_errors = await _gather(
        [_deezer_artist(db_path, name) for name in neighbour_names[:MAX_RELATED]]
    )
    errors += mapped_errors
    for artist_id in mapped:
        if artist_id and artist_id not in seed_ids and artist_id not in related_ids:
            related_ids.append(artist_id)

    # Deezer знает тех, кого ListenBrainz не нашёл, — добираем до потолка.
    if len(related_ids) < MAX_RELATED:
        related_lists, related_errors = await _gather(
            [_related(db_path, artist_id) for artist_id in seed_ids]
        )
        errors += related_errors
        for found in related_lists:
            for artist_id in found or []:
                if artist_id not in related_ids and artist_id not in seed_ids:
                    related_ids.append(artist_id)
    related_ids = related_ids[:MAX_RELATED]

    artist_ids = seed_ids + related_ids
    tops, top_errors = await _gather([_top(db_path, artist_id) for artist_id in artist_ids])
    errors += top_errors

    candidates: list[dict] = []
    for artist_id, raw in zip(artist_ids, tops):
        if not raw:
            continue
        origin = "seed" if artist_id in seed_ids else "similar"
        candidates += _tracks(raw, origin)

    # Свежие релизы артистов из лайков — впереди топа: любимый артист должен
    # приносить новое, а не только свои старые хиты. Семена тут не помощник:
    # топ вкуса часто состоит из недавних прослушиваний, а не из лайков.
    fresh_ids: list[str] = []
    for artist_id in liked_artist_ids:
        if artist_id and artist_id not in fresh_ids:
            fresh_ids.append(artist_id)
    fresh_ids = fresh_ids[:MAX_FRESH_ARTISTS]
    if fresh_ids:
        albums_by_artist, album_errors = await _gather(
            [_fresh_albums(db_path, artist_id) for artist_id in fresh_ids]
        )
        errors += album_errors
        pairs = [
            album
            for albums in albums_by_artist
            for album in (albums or [])
            if isinstance(album, dict)
        ]
        if pairs:
            tracks_by_album, track_errors = await _gather(
                [_album_tracks(db_path, album) for album in pairs]
            )
            errors += track_errors
            fresh: list[dict] = []
            for raw in tracks_by_album:
                fresh += _tracks(raw or [], "new")
            candidates = fresh + candidates

    return candidates


async def wave_for_user(
    db_path,
    user_id: str,
    limit: int = DEFAULT_LIMIT,
    *,
    seed_artist: str | None = None,
    now=None,
) -> dict:
    """Собирает волну для пользователя. Ошибка каталога — исключение, не пустота.

    Пустой список неотличим от «ничего не нашлось», а клиенту нужно знать, что
    Deezer не ответил: иначе он покажет «волна кончилась» вместо «попробуй позже».
    """
    limit = max(1, min(int(limit), MAX_LIMIT))
    moment = now or datetime.now(timezone.utc)

    history_data = read_history(db_path, user_id)
    tags_by_artist = _tags_by_artist(db_path)
    taste = recommend.profile(_actions(db_path, user_id, moment), tags_by_artist)
    session = _session_state(db_path, user_id, moment)
    seeds = _seed_rows(db_path, seed_artist, taste, session, history_data)

    # «Радио в стиле артиста» — это только этот артист и его соседи. История
    # пользователя и его лайки сюда не подмешиваются: иначе от «Сектора Газа»
    # остаются два трека, а остальное — то, что человек слушал вчера.
    explicit = deezer_artist_id(seed_artist)
    muted, more = artist_prefs.read_prefs(db_path, user_id)
    if muted:
        # Заглушённый артист не может быть семенем: иначе вся волна пойдёт от
        # него и тут же отфильтруется в пустоту.
        seeds = [seed for seed in seeds if seed["id"] not in muted]
    if explicit:
        seeds = [seed for seed in seeds if seed["from"] == "request"] or seeds[:1]

    # Режим отвечает на вопрос «откуда волна»: от конкретного артиста, от истории
    # или от чарта. Клиент показывает это человеку одной строкой.
    mode = "artist" if deezer_artist_id(seed_artist) else ("history" if seeds else "chart")

    errors: list[Exception] = []
    liked_ids: list[str] = []
    if not explicit:
        # Новинки любимых артистов — только для волны «по истории». В радио
        # конкретного артиста чужие новинки — тот самый мусор.
        for row in history_data.get("liked_seeds") or []:
            artist_id = deezer_artist_id(_field(row, "artist_id"))
            if artist_id and artist_id not in liked_ids:
                liked_ids.append(artist_id)
    candidates = await _candidates(db_path, seeds, errors, liked_ids)
    disliked = _disliked_tracks(db_path, user_id)
    familiar = {bare_artist(artist) for artist in history_data["familiar_artists"]}

    def rank(pool: list[dict]) -> list[dict]:
        scored = recommend.score_candidates(
            _keep(pool, history_data, disliked, muted),
            taste,
            tags_by_artist,
            familiar_artists=familiar,
        )
        for item in scored:
            # Треки самого семени идут первыми: человек либо явно попросил
            # артиста, либо это якорь вечера. Соседи — уже после.
            bonus = SEED_BONUS if item.get("origin") == "seed" else (NEW_BONUS if item.get("origin") == "new" else 0.0)
            # «Чаще этого артиста» из меню трека: поднимаем его выше соседей,
            # но не выше явного запроса.
            if more and deezer_artist_id(item.get("artist_id")) in more:
                bonus += MORE_ARTIST_BONUS
            item["score"] = round(
                item["score"]
                + bonus
                + recommend.adjustment(session, item["artist_key"], item["tags"], moment),
                6,
            )
        # В радио артиста его собственных треков должно быть больше двух: за это
        # человек и нажал «Радио <артист>», а не чтобы услышать два знакомых и
        # пятнадцать чужих.
        return recommend.order_wave(
            scored,
            limit,
            max_per_artist=ARTIST_RADIO_PER_ARTIST if explicit else recommend.DEFAULT_PER_ARTIST,
        )

    tracks = rank(candidates)

    # Жанровый баланс: один жанр не больше половины волны (в радио артиста не
    # нужно — там как раз один стиль и просили).
    if not explicit:
        tracks = cap_by_tag(tracks, tags_by_artist, limit)

    if len(tracks) < limit and not explicit:
        try:
            chart_tracks = _tracks(await _chart(db_path), "chart")
        except catalog.CatalogError as exc:
            errors.append(exc)
            chart_tracks = []
        if chart_tracks:
            # Чарт — добор в конец, а не участник баланса 40/60. Иначе при пустом
            # пуле похожих он занимает все «новые» слоты, и волна превращается в
            # глобальный топ, никак не связанный со вкусом. В радио артиста чарта
            # нет вовсе: там он гарантированно мимо.
            tracks += rank(chart_tracks)[: limit - len(tracks)]

    # «Забытое любимое»: 15% волны — то, что человек дослушивал, но не слушал
    # месяц. Вставляем равномерно, а не блоком в конце.
    if not explicit and tracks:
        want = max(2, round(limit * REDISCOVER_SHARE))
        taken = {track_key(track) for track in tracks}
        extra = [
            item
            for item in rediscover_tracks(db_path, user_id, want * 3)
            if track_key(item) not in taken
        ][:want]
        if extra:
            tracks = spread(tracks, extra, limit)

    if not tracks and errors:
        # Честная ошибка вместо пустого ответа: «Deezer недоступен» — это не «музыки нет».
        raise catalog.CatalogError(str(errors[0]))

    explanation = [
        name
        for name, weight in sorted(
            (taste.get("tags") or {}).items(), key=lambda pair: -float(pair[1])
        )
        if float(weight) > 0
    ][:3]

    return {
        "tracks": tracks,
        "limit": limit,
        "seed": {
            "mode": mode,
            "artists": [
                {"id": seed["id"], "name": seed["name"], "from": seed["from"]}
                for seed in seeds
            ],
            "chart_used": any(track.get("origin") == "chart" for track in tracks),
            "tags": explanation,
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
