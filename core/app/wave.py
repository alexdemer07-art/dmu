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

from . import (
    artist_prefs,
    catalog,
    discovery,
    enrich,
    genres,
    history,
    listenbrainz,
    matching,
    mix,
    recommend,
    stations,
    track_genres as track_genre_store,
)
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

# Жанровая волна: сколько любимых артистов смотрим для профиля, сколько
# представителей жанра тянем за топами и сколько «похожих» берём за раз.
MAX_TASTE_ARTISTS = 12
REPRESENTATIVES_PER_UMBRELLA = 2
MAX_REPRESENTATIVE_ARTISTS = 6
SIMILAR_REPRESENTATIVES = 3
# Сколько страниц/раундов расширяем пул, если не хватило «новых» или ядра.
MAX_EXPANSION_ROUNDS = 3
CORE_CHART_LIMITS = (50, 100, 200)
EXPLORE_CHART_LIMITS = (50, 100, 200)
# «Старые хиты» — популярные треки с альбомом старше трёх лет.
OLD_HIT_YEARS = 3
OLD_HIT_LOOKUPS = 12
# Избранное возвращается, если его не играли хотя бы столько дней.
FAVORITE_AGE_DAYS = 30
# «Знакомый артист» — лайк или дослушивание за последние семь дней.
FAMILIAR_DAYS = 7
# `exclude` из запроса: больше двух сотен id в GET всё равно не влезет.
EXCLUDE_LIMIT = 200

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


# Правила идентичности живут в `matching`: здесь только словарь → ключ.
VERSION_MARKERS = matching.VERSION_MARKERS
VERSION_SUFFIX = matching.VERSION_SUFFIX


def track_key(track: dict) -> TrackKey:
    """Ключ «этот же трек» для каталога и библиотеки.

    Сравниваем по артисту и названию, а не по id: у Deezer и у нашего трека
    идентификаторы разные (`3135556` против `tr_3135556`), а один и тот же трек
    приезжает из поиска, из топа артиста и из чарта — с разными полями.

    Название нормализуется: «Song», «Song (Remastered 2011)» и «Song - Radio Edit»
    для человека один трек, а волна с двумя его версиями подряд выглядит сломанной.
    """
    return matching.track_key(track.get("artist"), track.get("title"))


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


def liked_track_ids(
    db_path: Path, user_id: str, track_ids: Iterable[str]
) -> set[str]:
    """Какие из id треков пользователь лайкнул.

    Нужно карточкам волны: «забытое любимое» (`origin=favorite`) намеренно
    попадает в волну, и сердечко у такого трека должно быть заполнено, а не
    пустым, как у чужого.
    """
    ids = [str(item) for item in track_ids if str(item or "").strip()]
    if not ids:
        return set()
    found: set[str] = set()
    with connect(db_path) as conn:
        for start in range(0, len(ids), 400):
            chunk = ids[start : start + 400]
            marks = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT track_id FROM likes WHERE user_id = ? AND track_id IN ({marks})",
                (user_id, *chunk),
            ).fetchall()
            found.update(row["track_id"] for row in rows)
    return found


def to_song(
    track: dict,
    *,
    starred: bool = False,
    canonical_id: str | None = None,
    year: int | None = None,
) -> dict:
    """Карточка каталога → Subsonic `Child`.

    Идентификаторы с теми же префиксами, что пишет `api._save_wanted`
    (`tr_<deezer id>`): лайк из похожих треков попадёт в тот же трек библиотеки,
    а не создаст второй. `canonical_id` — готовый id канона из `persist_tracks`
    (у карточки из другого издания он не совпадает с её Deezer-id). `year` —
    год из каталога, если карточка Deezer его не несла (выдача поиска/чарта).
    """
    album_id = track.get("album_id") or ""
    artist_id = track.get("artist_id") or ""
    return {
        "id": canonical_id or f"tr_{track.get('id')}",
        "parent": f"al_{album_id}" if album_id else None,
        "isDir": False,
        "title": track.get("title"),
        "album": track.get("album"),
        "artist": track.get("artist"),
        "year": year if year is not None else track.get("year"),
        "duration": track.get("duration"),
        "suffix": "mp3",
        "contentType": "audio/mpeg",
        "coverArt": track.get("cover"),
        "albumId": f"al_{album_id}" if album_id else None,
        "artistId": f"ar_{artist_id}" if artist_id else None,
        "type": "music",
        "isVideo": False,
        # Волна бывает и «забытым любимым» — сердечко должно отражать лайк.
        "starred": "1970-01-01T00:00:00Z" if starred else None,
    }


def years_for(db_path, track_ids: Iterable[str]) -> dict[str, int]:
    """Годы выпуска из каталога по id треков (`tracks.year`, иначе `albums.year`)."""
    ids = [str(track_id) for track_id in track_ids if track_id]
    if not ids:
        return {}
    found: dict[str, int] = {}
    with connect(db_path) as conn:
        for start in range(0, len(ids), 400):
            chunk = ids[start : start + 400]
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                f"SELECT t.id AS id, COALESCE(t.year, al.year) AS year "
                f"FROM tracks t LEFT JOIN albums al ON al.id = t.album_id "
                f"WHERE t.id IN ({marks})",
                chunk,
            ):
                if row["year"]:
                    found[str(row["id"])] = int(row["year"])
    return found


def parse_exclude(raw: Any, limit: int = EXCLUDE_LIMIT) -> set[str]:
    """`exclude` из запроса → множество голых Deezer id треков.

    Принимает строку через запятую или готовый список/множество, снимает
    префикс `tr_`, выбрасывает пустые значения и оставляет последние
    `limit` id — чтобы длинный GET не разросся.
    """
    if raw is None:
        return set()
    parts: list[str] = []
    if isinstance(raw, str):
        parts = raw.split(",")
    else:
        for value in raw:
            if isinstance(value, str):
                parts.extend(value.split(","))
    ids: list[str] = []
    for part in parts:
        value = str(part or "").strip()
        if not value:
            continue
        if value.startswith("tr_"):
            value = value[3:]
        if value:
            ids.append(value)
    if limit > 0:
        ids = ids[-limit:]
    return set(ids)


def _annotate(
    items: Sequence[dict],
    *,
    umbrellas: Sequence[str] = (),
    leaves: Sequence[str] = (),
    familiar: bool = False,
    favorite: bool = False,
    explore: bool = False,
    origin: str | None = None,
) -> list[dict]:
    """Проставляет кандидатам поля, на которые смотрит `mix.compose`."""
    out: list[dict] = []
    for item in items:
        copy = dict(item)
        if origin:
            copy["origin"] = origin
        copy["umbrellas"] = list(dict.fromkeys(umbrellas))
        if leaves:
            copy["leaves"] = list(dict.fromkeys(leaves))
        copy["_fam"] = bool(familiar)
        copy["favorite"] = bool(favorite)
        copy["_explore"] = bool(explore)
        out.append(copy)
    return out


def _merge_candidates(candidates: Iterable[dict]) -> list[dict]:
    """Склеивает дубли из разных источников, сохраняя сильные признаки.

    Один и тот же трек может прийти из жанрового чарта (ядро), из чарта
    исследования и из похожих. Если он хотя бы раз оказался «своим»,
    фамильярным или избранным — это сильнее, чем «исследование».
    """
    by_id: dict[str, dict] = {}
    key_to_id: dict[TrackKey, str] = {}
    ordered: list[dict] = []
    for raw in candidates:
        if not isinstance(raw, dict):
            continue
        track_id = str(raw.get("id") or "")
        key = track_key(raw)
        if not track_id or not key[1]:
            continue
        target_id = track_id if track_id in by_id else key_to_id.get(key)
        if target_id is None:
            copy = dict(raw)
            copy["umbrellas"] = list(dict.fromkeys(raw.get("umbrellas") or ()))
            copy["_fam"] = bool(raw.get("_fam"))
            copy["favorite"] = bool(raw.get("favorite"))
            copy["_explore"] = bool(raw.get("_explore"))
            by_id[track_id] = copy
            key_to_id[key] = track_id
            ordered.append(copy)
            continue

        existing = by_id[target_id]
        existing["_fam"] = existing["_fam"] or bool(raw.get("_fam"))
        existing["favorite"] = existing["favorite"] or bool(raw.get("favorite"))
        existing["_explore"] = existing["_explore"] and bool(raw.get("_explore"))
        merged_umbrellas = list(existing["umbrellas"])
        for name in raw.get("umbrellas") or ():
            if name not in merged_umbrellas:
                merged_umbrellas.append(name)
        existing["umbrellas"] = merged_umbrellas
        if existing.get("origin") in ("chart", "old_hit", "adjacent") and raw.get("origin") not in (
            "chart",
            "old_hit",
            "adjacent",
        ):
            existing["origin"] = raw.get("origin")
    return ordered


def _round_robin(sources: Sequence[Sequence[dict]]) -> list[dict]:
    """Чередует источники исследования: соседи, чарт, старые хиты."""
    queues = [list(source) for source in sources if source]
    out: list[dict] = []
    while queues:
        alive: list[list[dict]] = []
        for queue in queues:
            if queue:
                out.append(queue.pop(0))
                if queue:
                    alive.append(queue)
        queues = alive
    return out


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
        year=track.get("year"),
    )


def persist_tracks(db_path, tracks: Iterable[dict]) -> dict[str, str]:
    """Заводит треки волны в каталог — одной транзакцией на всю волну.

    Возвращает отображение «сырой id карточки → id канона»: карточка из другого
    издания может свестись к уже существующему треку, и поверхности должны
    отдавать именно его id. Без этого волна неиграбельна и ничему не учится:
    `/rest/stream` и `scrobble` ищут трек в таблице `tracks`, а карточки Deezer
    туда попадали только через поиск или лайк. Цена по отдельности — около 15 мс
    на трек (коммит на медленном диске), поэтому все карточки идут в одном
    соединении и одном коммите: у 30 треков это один fsync, а не тридцать.

    Сбой базы не должен лишать человека музыки: возвращаем то, что успели, а
    причину пишем в лог — клиент всё равно получит список песен.
    """
    mapping: dict[str, str] = {}
    try:
        with connect(db_path) as conn:
            for track in tracks:
                card = _card(track)
                if card is None:
                    continue
                try:
                    canonical = ensure_track(conn, card)
                except sqlite3.Error as exc:  # один кривой трек не рушит волну
                    log.warning("волна: трек %s не заведён: %s", card.id, type(exc).__name__)
                    continue
                mapping[str(track.get("id"))] = canonical
    except sqlite3.Error as exc:
        log.warning("волна: каталог не обновлён: %s", type(exc).__name__)
    return mapping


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

        # «Знакомое» — лайк когда-либо или дослушивание за последние семь дней.
        familiar = conn.execute(
            """
            SELECT t.artist_id AS artist_id FROM likes l
              JOIN tracks t ON t.id = l.track_id WHERE l.user_id = ?
            UNION
            SELECT t.artist_id AS artist_id FROM listens l
              JOIN tracks t ON t.id = l.track_id
             WHERE l.user_id = ?
               AND l.played_at > datetime('now', ?)
               AND (
                   l.completed = 1
                   OR (t.duration > 0 AND l.seconds >= t.duration * 0.9)
               )
            UNION
            SELECT t.artist_id AS artist_id FROM plays p
              JOIN tracks t ON t.id = p.track_id
             WHERE p.user_id = ?
               AND p.played_at > datetime('now', ?)
               AND p.completed = 1
            """,
            (
                user_id,
                user_id,
                f"-{FAMILIAR_DAYS} days",
                user_id,
                f"-{FAMILIAR_DAYS} days",
            ),
        ).fetchall()

        # Избранное, которое давно не звучало: именно оно возвращается в
        # волну маленькой долей (~5%), а не исключается целиком.
        favorite_rows = conn.execute(
            """
            SELECT t.id AS track_id, t.title AS title, t.duration AS duration,
                   ar.name AS artist, ar.id AS artist_id,
                   al.name AS album, al.id AS album_id, al.cover_art AS cover
              FROM likes l
              JOIN tracks t ON t.id = l.track_id
              LEFT JOIN artists ar ON ar.id = t.artist_id
              LEFT JOIN albums al ON al.id = t.album_id
             WHERE l.user_id = ?
               AND t.artist_id IS NOT NULL
               AND NOT EXISTS (
                   SELECT 1 FROM listens li
                    WHERE li.user_id = l.user_id AND li.track_id = t.id
                      AND li.played_at > datetime('now', ?)
               )
               AND NOT EXISTS (
                   SELECT 1 FROM plays p
                    WHERE p.user_id = l.user_id AND p.track_id = t.id
                      AND p.played_at > datetime('now', ?)
               )
             ORDER BY l.created_at DESC, t.id
            """,
            (user_id, f"-{FAVORITE_AGE_DAYS} days", f"-{FAVORITE_AGE_DAYS} days"),
        ).fetchall()

    favorites: list[dict] = []
    for row in favorite_rows:
        raw_id = str(row["track_id"] or "")
        if raw_id.startswith("tr_"):
            raw_id = raw_id[3:]
        if not raw_id.isdigit():
            continue
        favorites.append(
            {
                "id": raw_id,
                "title": row["title"],
                "artist": row["artist"],
                "artist_id": bare_artist(row["artist_id"]),
                "album": row["album"],
                "album_id": str(row["album_id"] or "").removeprefix("al_"),
                "duration": row["duration"],
                "explicit": False,
                "preview": None,
                "cover": row["cover"],
                "source": "deezer",
                "origin": "favorite",
            }
        )

    return {
        "liked_seeds": liked_seeds,
        "played_seeds": played_seeds,
        "liked_keys": _keys(liked_tracks),
        "played_keys": _keys(played_tracks),
        "familiar_artists": {
            row["artist_id"] for row in familiar if row["artist_id"]
        },
        "favorites": favorites,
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
        "release_date": album.get("release_date"),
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


async def _resolve_genres(
    db_path, artists: Iterable[tuple[str, str]]
) -> dict[str, dict]:
    """Пакетно резолвит жанры артистов (листья и зонтики) через кэш."""
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for artist_id, name in artists:
        bare = bare_artist(artist_id)
        if not bare or bare in seen:
            continue
        seen.add(bare)
        pairs.append((bare, str(name or "")))
    if not pairs:
        return {}
    results = await asyncio.gather(
        *(genres.artist_genres(db_path, bare, name) for bare, name in pairs),
        return_exceptions=True,
    )
    out: dict[str, dict] = {}
    for (bare, _), result in zip(pairs, results):
        if isinstance(result, Exception):
            log.warning("жанры: %s не получены: %s", bare, type(result).__name__)
            out[bare] = {"leaves": [], "umbrellas": []}
        elif isinstance(result, dict):
            out[bare] = result
        else:
            out[bare] = {"leaves": [], "umbrellas": []}
    return out


def _representatives(
    taste_artists: Sequence[dict],
    resolved: dict[str, dict],
    core_families: Sequence[str],
) -> list[dict]:
    core_set = set(core_families)
    selected: list[dict] = []
    for entry in taste_artists:
        umbrellas = resolved.get(entry["id"], {}).get("umbrellas") or []
        if core_set & set(umbrellas):
            selected.append({**entry, "umbrellas": list(umbrellas)})
    return selected


def _filter_personal(
    candidates: Iterable[dict],
    history_data: dict,
    disliked: set[str],
    muted: set[str],
    exclude: set[str],
    recent_artists: set[str] = frozenset(),
) -> list[dict]:
    played = set(history_data.get("played_keys") or ())
    liked = set(history_data.get("liked_keys") or ())
    out: list[dict] = []
    for item in candidates:
        if not isinstance(item, dict):
            continue
        track_id = str(item.get("id") or "")
        if not track_id or track_id in exclude:
            continue
        if f"tr_{track_id}" in disliked:
            continue
        if deezer_artist_id(item.get("artist_id")) in muted:
            continue
        key = track_key(item)
        if key in played:
            continue
        if key in liked and not item.get("favorite"):
            continue
        copy = dict(item)
        artist = bare_artist(item.get("artist_id")) if item.get("artist_id") else ""
        copy["_recent_artist"] = bool(artist and artist in recent_artists)
        out.append(copy)
    return out


def _artists_of_tracks(db_path, track_ids: Iterable[str]) -> set[str]:
    """Bare Deezer-id артистов треков из `exclude` (то, что уже в очереди)."""
    ids = [f"tr_{str(value).strip()}" for value in track_ids if str(value).strip()]
    if not ids:
        return set()
    result: set[str] = set()
    with connect(db_path) as conn:
        for start in range(0, len(ids), 400):
            chunk = ids[start : start + 400]
            marks = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT DISTINCT artist_id FROM tracks WHERE id IN ({marks})",
                chunk,
            ).fetchall()
            for row in rows:
                if row["artist_id"]:
                    result.add(bare_artist(row["artist_id"]))
    return result


def _artist_names(db_path, artist_ids: Iterable[str]) -> dict[str, str]:
    """Имена артистов одним заходом в базу (bare id → name)."""
    cleaned = [str(a) for a in artist_ids if str(a or "").strip()]
    names: dict[str, str] = {}
    if not cleaned:
        return names
    with connect(db_path) as conn:
        for start in range(0, len(cleaned), 400):
            chunk = cleaned[start : start + 400]
            ids = [f"ar_{a}" if not str(a).startswith("ar_") else str(a) for a in chunk]
            marks = ",".join("?" for _ in ids)
            rows = conn.execute(
                f"SELECT id, name FROM artists WHERE id IN ({marks})", ids
            ).fetchall()
            by_full = {row["id"]: row["name"] for row in rows}
            for bare in chunk:
                full = bare if bare.startswith("ar_") else f"ar_{bare}"
                names[bare] = str(by_full.get(full) or "")
    return names


def _artist_last_played(db_path, user_id: str) -> dict[str, str]:
    """Последнее прослушивание каждого артиста (bare id → iso-строка)."""
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT artist_id, MAX(played_at) AS last_play FROM (
                SELECT t.artist_id AS artist_id, l.played_at AS played_at
                  FROM listens l JOIN tracks t ON t.id = l.track_id
                 WHERE l.user_id = ?
                UNION ALL
                SELECT t.artist_id AS artist_id, p.played_at AS played_at
                  FROM plays p JOIN tracks t ON t.id = p.track_id
                 WHERE p.user_id = ?
            )
            WHERE artist_id IS NOT NULL
            GROUP BY artist_id
            """,
            (user_id, user_id),
        ).fetchall()
    return {
        bare_artist(row["artist_id"]): str(row["last_play"] or "")
        for row in rows
        if row["artist_id"]
    }


def _ordered_favorites(
    favorites: Iterable[dict], last_played: dict[str, str]
) -> list[dict]:
    """Честная очередь избранного: кто не играл / играл давнее — первым.

    Ранжирование не зависит от веса вкуса: внутри куска возьмётся по одному
    треку с разных артистов, а `exclude` очереди и недавние прослушивания
    сдвинут следующих.
    """
    def rank(item: dict) -> tuple:
        artist = bare_artist(item.get("artist_id")) if item.get("artist_id") else ""
        last = last_played.get(artist, "")
        return (
            0 if not last else 1,
            last,
            artist,
            str(item.get("title") or "").casefold(),
            str(item.get("id") or ""),
        )

    ordered: list[dict] = []
    for index, item in enumerate(sorted(favorites, key=rank)):
        copy = dict(item)
        copy["_favorite_rank"] = index
        ordered.append(copy)
    return ordered


def _score_genre_pool(
    candidates: Sequence[dict],
    taste: dict,
    familiar: set[str],
    session: dict,
    more: set[str],
    moment,
) -> list[dict]:
    tags_map: dict[str, list[str]] = {}
    for item in candidates:
        if item.get("umbrellas"):
            tags_map[str(item.get("artist_id") or item.get("artist") or "")] = list(
                item["umbrellas"]
            )
    annotations = {
        str(item.get("id")): (
            bool(item.get("_fam")),
            bool(item.get("_explore")),
            bool(item.get("favorite")),
        )
        for item in candidates
    }
    scored = recommend.score_candidates(
        candidates,
        taste,
        tags_map,
        familiar_artists=familiar,
    )
    out: list[dict] = []
    for item in scored:
        fam, explore, favorite = annotations.get(
            str(item.get("id")), (False, False, False)
        )
        item["familiar"] = bool(fam)
        item["favorite"] = bool(favorite)
        item.pop("_fam", None)
        item.pop("_explore", None)
        if explore:
            item["umbrellas"] = []
            item["familiar"] = False
            item["favorite"] = False
            item["score"] = 0.0
        else:
            bonus = NEW_BONUS if item.get("origin") == "new" else 0.0
            if more and deezer_artist_id(item.get("artist_id")) in more:
                bonus += MORE_ARTIST_BONUS
            item["score"] = round(
                float(item.get("score") or 0.0)
                + bonus
                + recommend.adjustment(
                    session,
                    item.get("artist_key") or "",
                    item.get("tags") or [],
                    moment,
                ),
                6,
            )
        out.append(item)
    return out


async def _old_hit_candidates(db_path, raw_chart: Sequence[dict]) -> list[dict]:
    """Старые хиты: популярные треки чарта с альбомом старше `OLD_HIT_YEARS`."""
    current_year = datetime.now(timezone.utc).year
    picks: list[tuple[dict, str]] = []
    seen_albums: set[str] = set()
    for raw in raw_chart:
        album = raw.get("album") or {}
        album_id = str(album.get("id") or "")
        if not album_id or album_id in seen_albums:
            continue
        seen_albums.add(album_id)
        picks.append((raw, album_id))
        if len(picks) >= OLD_HIT_LOOKUPS:
            break
    if not picks:
        return []
    results = await asyncio.gather(
        *(
            catalog.deezer(f"/album/{album_id}", {}, db_path, ttl=WAVE_CACHE_TTL)
            for _, album_id in picks
        ),
        return_exceptions=True,
    )
    found: list[tuple[int, dict]] = []
    for (raw, _), result in zip(picks, results):
        if isinstance(result, Exception) or not isinstance(result, dict):
            continue
        release = str(result.get("release_date") or "")
        try:
            year = int(release[:4])
        except ValueError:
            continue
        if current_year - year < OLD_HIT_YEARS:
            continue
        item = catalog.track_item(raw)
        item["origin"] = "old_hit"
        item["_popularity"] = int(raw.get("rank") or 0)
        found.append((int(raw.get("rank") or 0), item))
    found.sort(key=lambda pair: (-pair[0], str(pair[1].get("id") or "")))
    return [item for _, item in found]


async def _genre_candidates_round(
    db_path,
    history_data: dict,
    taste_artists: Sequence[dict],
    resolved: dict[str, dict],
    core_families: Sequence[str],
    round_index: int,
    errors: list[Exception],
) -> list[dict]:
    core_set = set(core_families)
    core_items: list[dict] = []
    favorites_items: list[dict] = []
    adjacent: list[dict] = []

    # 1. Жанровые чарты Deezer по зонтикам ядра.
    chart_calls: list[Any] = []
    chart_meta: list[str] = []
    chart_limit = CORE_CHART_LIMITS[min(round_index, len(CORE_CHART_LIMITS) - 1)]
    for umbrella in core_families:
        for genre_id in genres.UMBRELLA_DEEZER_GENRES.get(umbrella, ()):
            chart_meta.append(umbrella)
            chart_calls.append(
                catalog.deezer(
                    f"/chart/{genre_id}/tracks",
                    {"limit": chart_limit},
                    db_path,
                    ttl=WAVE_CACHE_TTL,
                )
            )
    chart_values, chart_errors = await _gather(chart_calls)
    errors += chart_errors
    for umbrella, raw in zip(chart_meta, chart_values):
        if not isinstance(raw, dict):
            continue
        data = [item for item in (raw.get("data") or []) if isinstance(item, dict)]
        core_items += _annotate(
            _tracks(data, "genre"), umbrellas=[umbrella], origin="genre"
        )

    # 2. Топы представителей жанров из истории.
    core_reps = _representatives(taste_artists, resolved, core_families)
    rep_limit = min(len(core_reps), MAX_REPRESENTATIVE_ARTISTS * (round_index + 1))
    reps = core_reps[:rep_limit]
    if reps:
        values, rep_errors = await _gather([_top(db_path, rep["id"]) for rep in reps])
        errors += rep_errors
        for rep, raw in zip(reps, values):
            if not raw:
                continue
            umbrellas = resolved.get(rep["id"], {}).get("umbrellas") or []
            core_items += _annotate(
                _tracks(raw, "artist"), umbrellas=umbrellas, origin="artist"
            )

    # 3. Похожие на моих артистов: свои зонтики — в ядро, чужие — в соседние.
    if core_reps:
        sim_count = SIMILAR_REPRESENTATIVES + round_index
        names = [rep["name"] for rep in core_reps[:sim_count] if rep.get("name")]
        similar_lists, similar_errors = await _gather(
            [_similar_artists(db_path, name) for name in names]
        )
        errors += similar_errors
        neighbor_names: list[str] = []
        for items in similar_lists:
            for item in items or []:
                name = str(item.get("name") or "")
                if name and name not in neighbor_names:
                    neighbor_names.append(name)

        related_pool = min(MAX_RELATED + 5 * round_index, 15)
        mapped_names = neighbor_names[:related_pool]
        mapped, mapped_errors = await _gather(
            [_deezer_artist(db_path, name) for name in mapped_names]
        )
        errors += mapped_errors
        related_ids: list[str] = []
        related_names: dict[str, str] = {}
        rep_ids = {rep["id"] for rep in core_reps}
        for name, artist_id in zip(mapped_names, mapped):
            if artist_id and artist_id not in related_ids and artist_id not in rep_ids:
                related_ids.append(artist_id)
                related_names[artist_id] = name
        if len(related_ids) < MAX_RELATED:
            rep_ids_for_related = [rep["id"] for rep in core_reps[:SIMILAR_REPRESENTATIVES]]
            related_lists, related_errors = await _gather(
                [_related(db_path, artist_id) for artist_id in rep_ids_for_related]
            )
            errors += related_errors
            for found in related_lists:
                for artist_id in found or ():
                    if artist_id not in related_ids and artist_id not in rep_ids:
                        related_ids.append(artist_id)
                        related_names.setdefault(artist_id, "")
        related_ids = related_ids[:related_pool]
        if related_ids:
            resolved_related = await _resolve_genres(
                db_path,
                [(artist_id, related_names.get(artist_id, "")) for artist_id in related_ids],
            )
            values, top_errors = await _gather(
                [_top(db_path, artist_id) for artist_id in related_ids]
            )
            errors += top_errors
            for artist_id, raw in zip(related_ids, values):
                if not raw:
                    continue
                umbrellas = resolved_related.get(artist_id, {}).get("umbrellas") or []
                if umbrellas and (set(umbrellas) & core_set):
                    core_items += _annotate(
                        _tracks(raw, "similar"),
                        umbrellas=umbrellas,
                        origin="similar",
                    )
                else:
                    adjacent += _annotate(
                        _tracks(raw, "adjacent"),
                        umbrellas=(),
                        familiar=False,
                        favorite=False,
                        explore=True,
                        origin="adjacent",
                    )

    # 4. Свежие релизы любимых артистов и 5. давно не игранное избранное.
    if round_index == 0:
        liked_ids: list[str] = []
        for row in history_data.get("liked_seeds") or []:
            artist_id = deezer_artist_id(_field(row, "artist_id"))
            if artist_id and artist_id not in liked_ids:
                liked_ids.append(artist_id)
        fresh_ids = liked_ids[:MAX_FRESH_ARTISTS]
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
                for raw in tracks_by_album:
                    core_items += _annotate(
                        _tracks(raw or [], "new"),
                        umbrellas=(),
                        familiar=True,
                        origin="new",
                    )
        favorites_items = _annotate(
            [dict(item) for item in history_data.get("favorites") or []],
            umbrellas=(),
            familiar=True,
            favorite=True,
            origin="favorite",
        )

    # 6. Исследование: соседние жанры, глобальный чарт, старые хиты.
    chart_raw: list[dict] = []
    try:
        chart_limit = EXPLORE_CHART_LIMITS[
            min(round_index, len(EXPLORE_CHART_LIMITS) - 1)
        ]
        chart_raw = await _chart(db_path, limit=chart_limit)
    except catalog.CatalogError as exc:
        errors.append(exc)
    old_items = await _old_hit_candidates(db_path, chart_raw)
    old_items = _annotate(
        old_items,
        umbrellas=(),
        familiar=False,
        favorite=False,
        explore=True,
        origin="old_hit",
    )
    chart_items = _annotate(
        _tracks(chart_raw, "chart"),
        umbrellas=(),
        familiar=False,
        favorite=False,
        explore=True,
        origin="chart",
    )
    explore = _round_robin([adjacent, chart_items, old_items])
    return favorites_items + core_items + explore


def _clean_tracks(tracks: Iterable[dict]) -> list[dict]:
    return [
        {key: value for key, value in item.items() if not str(key).startswith("_")}
        for item in tracks
    ]


def _cached_artist_genres(db_path, artist_ids: Iterable[Any]) -> dict[str, dict]:
    """Листья и зонтики артистов из уже лежащего `artist_genres` (без сети)."""
    ids = sorted(
        {bare_artist(aid) for aid in artist_ids if bare_artist(aid)}
    )
    if not ids:
        return {}
    found: dict[str, dict] = {}
    with connect(db_path) as conn:
        for start in range(0, len(ids), 400):
            chunk = ids[start : start + 400]
            marks = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT artist_id, genres FROM artist_genres WHERE artist_id IN ({marks})",
                chunk,
            ).fetchall()
            for row in rows:
                try:
                    data = json.loads(row["genres"])
                except (TypeError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue
                raw_leaves = {str(name) for name in data.get("leaves") or ()}
                raw_umbrellas = {str(name) for name in data.get("umbrellas") or ()}
                leaves = [name for name in genres.LEAVES if name in raw_leaves]
                umbrellas = [name for name in genres.UMBRELLAS if name in raw_umbrellas]
                if leaves or umbrellas:
                    found[str(row["artist_id"])] = {
                        "leaves": leaves,
                        "umbrellas": umbrellas,
                    }
    return found


def _apply_effective_umbrellas(db_path, items: Iterable[dict]) -> list[dict]:
    """Ставит кандидатам эффективные жанры: per-track → artist-cache → fallback карточки."""
    items_list = [item for item in items if isinstance(item, dict)]
    ids = [_track_store_id(item) for item in items_list]
    own = track_genre_store.own_genres_for_tracks(
        db_path, [track_id for track_id in ids if track_id]
    )
    artist_map = _cached_artist_genres(
        db_path, [item.get("artist_id") for item in items_list]
    )
    for item, track_id in zip(items_list, ids):
        data = own.get(track_id) if track_id else None
        if data and data.get("umbrellas"):
            item["leaves"] = list(data.get("leaves") or ())
            item["umbrellas"] = list(data["umbrellas"])
            item["_genre_source"] = "track"
            continue
        artist = bare_artist(item.get("artist_id")) if item.get("artist_id") else ""
        cached = artist_map.get(artist) if artist else None
        if cached:
            if cached.get("leaves"):
                item["leaves"] = list(cached["leaves"])
            if cached.get("umbrellas"):
                item["umbrellas"] = list(cached["umbrellas"])
            item["_genre_source"] = "artist"
    return items_list


def _catalog_cards(db_path, track_ids: Iterable[str]) -> list[dict]:
    """Строки каталога по id треков → карточки в форме кандидатов волны."""
    ids = [str(item).strip() for item in track_ids if str(item or "").strip()]
    if not ids:
        return []
    rows_by_id: dict[str, Any] = {}
    with connect(db_path) as conn:
        for start in range(0, len(ids), 400):
            chunk = ids[start : start + 400]
            marks = ",".join("?" for _ in chunk)
            rows = conn.execute(
                "SELECT t.id AS id, t.title AS title, t.duration AS duration, "
                "t.album_id AS album_id, t.artist_id AS artist_id, "
                "t.is_uncensored AS is_uncensored, "
                "al.name AS album, al.cover_art AS cover, ar.name AS artist "
                "FROM tracks t LEFT JOIN albums al ON al.id = t.album_id "
                "LEFT JOIN artists ar ON ar.id = t.artist_id "
                f"WHERE t.id IN ({marks})",
                chunk,
            ).fetchall()
            for row in rows:
                rows_by_id[str(row["id"])] = row
    out: list[dict] = []
    for track_id in ids:
        row = rows_by_id.get(track_id)
        if row is None:
            continue
        raw_id = track_id[3:] if track_id.startswith("tr_") else track_id
        if not raw_id.isdigit():
            continue
        album_id = str(row["album_id"] or "")
        if album_id.startswith("al_"):
            album_id = album_id[3:]
        artist_id = str(row["artist_id"] or "")
        if artist_id.startswith("ar_"):
            artist_id = artist_id[3:]
        out.append(
            {
                "id": raw_id,
                "title": row["title"] or "",
                "artist": row["artist"],
                "artist_id": artist_id,
                "album": row["album"],
                "album_id": album_id,
                "duration": row["duration"],
                "explicit": bool(row["is_uncensored"]),
                "preview": None,
                "cover": row["cover"],
                "source": "deezer",
            }
        )
    return out


def _select_explicit(
    candidates: Sequence[dict], limit: int, *, max_per_artist: int = MAX_PER_ARTIST
) -> list[dict]:
    """Порядок явной волны: без квот, ≤max_per_artist и без соседей одного артиста."""
    cap = max(0, int(limit))
    if cap == 0:
        return []
    remaining = [item for item in candidates if isinstance(item, dict)]
    out: list[dict] = []
    counts: dict[str, int] = {}
    last: str | None = None
    while len(out) < cap:
        chosen: int | None = None
        for allow_same_artist in (False, True):
            for index, item in enumerate(remaining):
                artist = str(
                    item.get("artist_id") or item.get("artist") or item.get("id") or ""
                )
                if not artist or counts.get(artist, 0) >= max_per_artist:
                    continue
                if not allow_same_artist and artist == last:
                    continue
                chosen = index
                break
            if chosen is not None:
                break
        if chosen is None:
            break
        item = remaining.pop(chosen)
        artist = str(
            item.get("artist_id") or item.get("artist") or item.get("id") or ""
        )
        counts[artist] = counts.get(artist, 0) + 1
        last = artist
        out.append(item)
    return out


async def _genre_wave_fresh(
    db_path,
    umbrella: str,
    taste_artists: Sequence[dict],
    resolved: dict[str, dict],
    round_index: int,
    *,
    discover: bool = True,
) -> tuple[list[dict], list[Exception]]:
    """Один раунд пула явной волны по зонтику."""
    items: list[dict] = []
    errors: list[Exception] = []
    chart_ids = genres.UMBRELLA_DEEZER_GENRES.get(umbrella, ())
    if chart_ids:
        chart_limit = CORE_CHART_LIMITS[min(round_index, len(CORE_CHART_LIMITS) - 1)]
        calls = [
            catalog.deezer(
                f"/chart/{genre_id}/tracks",
                {"limit": chart_limit},
                db_path,
                ttl=WAVE_CACHE_TTL,
            )
            for genre_id in chart_ids
        ]
        values, chart_errors = await _gather(calls)
        errors += chart_errors
        for raw in values:
            if not isinstance(raw, dict):
                continue
            data = [item for item in (raw.get("data") or []) if isinstance(item, dict)]
            items += _annotate(
                _tracks(data, "genre"),
                umbrellas=[umbrella],
                familiar=False,
                favorite=False,
                explore=False,
                origin="genre",
            )

    core_reps = _representatives(taste_artists, resolved, [umbrella])
    rep_limit = min(len(core_reps), MAX_REPRESENTATIVE_ARTISTS * (round_index + 1))
    reps = core_reps[:rep_limit]
    if reps:
        values, _rep_errors = await _gather([_top(db_path, rep["id"]) for rep in reps])
        for rep, raw in zip(reps, values):
            if not raw:
                continue
            umbrellas = resolved.get(rep["id"], {}).get("umbrellas") or [umbrella]
            items += _annotate(
                _tracks(raw, "artist"),
                umbrellas=umbrellas,
                familiar=False,
                favorite=False,
                explore=False,
                origin="artist",
            )

    if core_reps:
        sim_count = SIMILAR_REPRESENTATIVES + round_index
        names = [rep["name"] for rep in core_reps[:sim_count] if rep.get("name")]
        if names:
            similar_lists, _similar_errors = await _gather(
                [_similar_artists(db_path, name) for name in names]
            )
            neighbor_names: list[str] = []
            for found in similar_lists:
                for item in found or []:
                    name = str(item.get("name") or "")
                    if name and name not in neighbor_names:
                        neighbor_names.append(name)
            related_pool = min(MAX_RELATED + 5 * round_index, 15)
            mapped_names = neighbor_names[:related_pool]
            related_ids: list[str] = []
            related_names: dict[str, str] = {}
            mapping, _mapping_errors = await _gather(
                [_deezer_artist(db_path, name) for name in mapped_names]
            )
            rep_ids = {rep["id"] for rep in core_reps}
            for name, artist_id in zip(mapped_names, mapping):
                if artist_id and artist_id not in related_ids and artist_id not in rep_ids:
                    related_ids.append(artist_id)
                    related_names[artist_id] = name
            if len(related_ids) < MAX_RELATED:
                related_lists, _related_errors = await _gather(
                    [
                        _related(db_path, rep["id"])
                        for rep in core_reps[:SIMILAR_REPRESENTATIVES]
                    ]
                )
                for found in related_lists:
                    for artist_id in found or ():
                        if artist_id not in related_ids and artist_id not in rep_ids:
                            related_ids.append(artist_id)
                            related_names.setdefault(artist_id, "")
            related_ids = related_ids[:related_pool]
            if related_ids:
                resolved_related = await _resolve_genres(
                    db_path,
                    [(aid, related_names.get(aid, "")) for aid in related_ids],
                )
                values, _top_errors = await _gather(
                    [_top(db_path, artist_id) for artist_id in related_ids]
                )
                for artist_id, raw in zip(related_ids, values):
                    if not raw:
                        continue
                    umbrellas = resolved_related.get(artist_id, {}).get("umbrellas") or []
                    if umbrella not in umbrellas:
                        continue
                    items += _annotate(
                        _tracks(raw, "similar"),
                        umbrellas=umbrellas,
                        familiar=False,
                        favorite=False,
                        explore=False,
                        origin="similar",
                    )

    if discover:
        cached_tracks = discovery.cached_tag_tracks(db_path, umbrella)
        if cached_tracks is None:
            if round_index == 0:
                discovery.schedule_warm_tag(db_path, umbrella)
        elif cached_tracks:
            items += _annotate(
                _tracks(cached_tracks, "discovery"),
                umbrellas=[umbrella],
                familiar=False,
                favorite=False,
                explore=False,
                origin="discovery",
            )

    # Глобальный чарт — мягкий добор: без своего жанра он отфильтруется ниже.
    try:
        chart_limit = EXPLORE_CHART_LIMITS[min(round_index, len(EXPLORE_CHART_LIMITS) - 1)]
        chart_raw = await _chart(db_path, limit=chart_limit)
    except catalog.CatalogError:
        chart_raw = []
    if chart_raw:
        items += _annotate(
            _tracks(chart_raw, "chart"),
            umbrellas=(),
            familiar=False,
            favorite=False,
            explore=False,
            origin="chart",
        )
    return items, errors


async def _resolved_taste(
    db_path, actions: list[dict]
) -> tuple[list[dict], dict[str, dict]]:
    """Артисты вкуса и их закэшированные жанры для явных жанровых волн."""
    base_taste = recommend.profile(actions, {})
    artist_weights = base_taste.get("artists") or {}
    positive_ids = sorted(
        (aid for aid, weight in artist_weights.items() if float(weight or 0.0) > 0.0),
        key=lambda aid: (-float(artist_weights[aid]), aid),
    )
    names = _artist_names(db_path, positive_ids)
    top_ids = positive_ids[:MAX_TASTE_ARTISTS]
    resolved = await _resolve_genres(
        db_path, [(aid, names.get(aid, "")) for aid in top_ids]
    )
    for aid in positive_ids[len(top_ids):]:
        if aid in resolved:
            continue
        cached = genres.cached_genres(db_path, aid)
        if cached and cached.get("umbrellas"):
            resolved[aid] = cached
    taste_artists = [
        {
            "id": aid,
            "name": names.get(aid, ""),
            "weight": float(artist_weights[aid]),
        }
        for aid in positive_ids
        if resolved.get(aid, {}).get("umbrellas")
    ]
    return taste_artists, resolved


async def _genre_wave(
    db_path,
    user_id: str,
    limit: int,
    *,
    umbrella: str,
    actions: list[dict],
    history_data: dict,
    disliked: set[str],
    muted: set[str],
    exclude_ids: Iterable[str],
    moment,
    track_genres: bool = True,
    discover: bool = True,
) -> dict:
    """Явная волна по зонтику: только его треки, без квот 80/20 и чужих жанров."""
    if umbrella not in genres.UMBRELLAS:
        raise catalog.CatalogError(f"Unknown genre: {umbrella}")

    taste_artists, resolved = await _resolved_taste(db_path, actions)
    exclude = parse_exclude(exclude_ids)
    errors: list[Exception] = []
    pool: list[dict] = []
    selected: list[dict] = []
    for round_index in range(MAX_EXPANSION_ROUNDS):
        fresh, round_errors = await _genre_wave_fresh(
            db_path,
            umbrella,
            taste_artists,
            resolved,
            round_index,
            discover=discover,
        )
        errors += round_errors
        pool = _merge_candidates(pool + fresh)
        _apply_effective_umbrellas(db_path, pool)
        matching = [
            item
            for item in pool
            if umbrella in (item.get("umbrellas") or ())
        ]
        kept = _keep(matching, history_data, disliked, muted)
        if exclude:
            kept = [item for item in kept if str(item.get("id") or "") not in exclude]
        selected = _select_explicit(kept, limit)
        if len(selected) >= limit:
            break

    if track_genres:
        _enqueue_missing_genres(db_path, pool, selected=selected)
    if not selected and errors:
        raise catalog.CatalogError(str(errors[0]))
    tracks = _clean_tracks(selected)
    return {
        "tracks": tracks,
        "limit": limit,
        "seed": {
            "mode": "genre",
            "artists": [],
            "chart_used": any(track.get("origin") == "chart" for track in tracks),
            "tags": [umbrella],
        },
    }


async def _subgenre_wave_fresh(
    db_path,
    leaf: str,
    umbrella: str,
    taste_artists: Sequence[dict],
    resolved: dict[str, dict],
    round_index: int,
    limit: int,
    *,
    discover: bool = True,
) -> tuple[list[dict], list[Exception]]:
    """Один раунд пула явной волны по поджанру (листу)."""
    items: list[dict] = []
    errors: list[Exception] = []

    catalog_limit = max(100, limit * 2) * (round_index + 1)
    tag_ids = track_genre_store.tracks_with_tag(db_path, "leaf", leaf, limit=catalog_limit)
    cards = _catalog_cards(db_path, tag_ids) if tag_ids else []
    if cards:
        items += _annotate(
            cards,
            umbrellas=(),
            familiar=False,
            favorite=False,
            explore=False,
            origin="catalog",
        )

    chart_ids = genres.UMBRELLA_DEEZER_GENRES.get(umbrella, ())
    if chart_ids:
        chart_limit = CORE_CHART_LIMITS[min(round_index, len(CORE_CHART_LIMITS) - 1)]
        calls = [
            catalog.deezer(
                f"/chart/{genre_id}/tracks",
                {"limit": chart_limit},
                db_path,
                ttl=WAVE_CACHE_TTL,
            )
            for genre_id in chart_ids
        ]
        values, chart_errors = await _gather(calls)
        errors += chart_errors
        for raw in values:
            if not isinstance(raw, dict):
                continue
            data = [item for item in (raw.get("data") or []) if isinstance(item, dict)]
            items += _annotate(
                _tracks(data, "genre"),
                umbrellas=[umbrella],
                familiar=False,
                favorite=False,
                explore=False,
                origin="genre",
            )

    leaf_reps = [
        rep
        for rep in taste_artists
        if leaf in (resolved.get(rep["id"], {}).get("leaves") or ())
    ]
    rep_limit = min(len(leaf_reps), MAX_REPRESENTATIVE_ARTISTS * (round_index + 1))
    reps = leaf_reps[:rep_limit]
    if reps:
        values, _rep_errors = await _gather([_top(db_path, rep["id"]) for rep in reps])
        for rep, raw in zip(reps, values):
            if not raw:
                continue
            data = resolved.get(rep["id"], {})
            items += _annotate(
                _tracks(raw, "artist"),
                umbrellas=data.get("umbrellas") or (),
                leaves=data.get("leaves") or (),
                familiar=False,
                favorite=False,
                explore=False,
                origin="artist",
            )

    if leaf_reps:
        sim_count = SIMILAR_REPRESENTATIVES + round_index
        names = [rep["name"] for rep in leaf_reps[:sim_count] if rep.get("name")]
        if names:
            similar_lists, _similar_errors = await _gather(
                [_similar_artists(db_path, name) for name in names]
            )
            neighbor_names: list[str] = []
            for found in similar_lists:
                for item in found or []:
                    name = str(item.get("name") or "")
                    if name and name not in neighbor_names:
                        neighbor_names.append(name)
            related_pool = min(MAX_RELATED + 5 * round_index, 15)
            mapped_names = neighbor_names[:related_pool]
            mapping, _mapping_errors = await _gather(
                [_deezer_artist(db_path, name) for name in mapped_names]
            )
            related_ids: list[str] = []
            related_names: dict[str, str] = {}
            rep_ids = {rep["id"] for rep in leaf_reps}
            for name, artist_id in zip(mapped_names, mapping):
                if artist_id and artist_id not in related_ids and artist_id not in rep_ids:
                    related_ids.append(artist_id)
                    related_names[artist_id] = name
            if len(related_ids) < MAX_RELATED:
                related_lists, _related_errors = await _gather(
                    [
                        _related(db_path, rep["id"])
                        for rep in leaf_reps[:SIMILAR_REPRESENTATIVES]
                    ]
                )
                for found in related_lists:
                    for artist_id in found or ():
                        if artist_id not in related_ids and artist_id not in rep_ids:
                            related_ids.append(artist_id)
                            related_names.setdefault(artist_id, "")
            related_ids = related_ids[:related_pool]
            if related_ids:
                resolved_related = await _resolve_genres(
                    db_path,
                    [(aid, related_names.get(aid, "")) for aid in related_ids],
                )
                values, _top_errors = await _gather(
                    [_top(db_path, artist_id) for artist_id in related_ids]
                )
                for artist_id, raw in zip(related_ids, values):
                    if not raw:
                        continue
                    data = resolved_related.get(artist_id, {})
                    if leaf not in (data.get("leaves") or ()):
                        continue
                    items += _annotate(
                        _tracks(raw, "similar"),
                        umbrellas=data.get("umbrellas") or (),
                        leaves=data.get("leaves") or (),
                        familiar=False,
                        favorite=False,
                        explore=False,
                        origin="similar",
                    )

    if discover:
        cached_tags = discovery.cached_tag_tracks(db_path, leaf)
        if cached_tags is None:
            if round_index == 0:
                discovery.schedule_warm_tag(db_path, leaf)
        elif cached_tags:
            items += _annotate(
                _tracks(cached_tags, "discovery"),
                umbrellas=[umbrella],
                leaves=[leaf],
                familiar=False,
                favorite=False,
                explore=False,
                origin="discovery",
            )
        if cards:
            seed = cards[0]
            seed_id = _track_store_id(seed)
            mix_tracks = discovery.cached_mix_tracks(db_path, seed_id)
            if mix_tracks is None:
                if round_index == 0:
                    discovery.schedule_warm_track(
                        db_path,
                        seed_id,
                        artist=str(seed.get("artist") or ""),
                        title=str(seed.get("title") or ""),
                    )
            elif mix_tracks:
                items += _annotate(
                    _tracks(mix_tracks, "discovery"),
                    umbrellas=[umbrella],
                    leaves=[leaf],
                    familiar=False,
                    favorite=False,
                    explore=False,
                    origin="discovery",
                )

    try:
        chart_limit = EXPLORE_CHART_LIMITS[min(round_index, len(EXPLORE_CHART_LIMITS) - 1)]
        chart_raw = await _chart(db_path, limit=chart_limit)
    except catalog.CatalogError:
        chart_raw = []
    if chart_raw:
        items += _annotate(
            _tracks(chart_raw, "chart"),
            umbrellas=(),
            familiar=False,
            favorite=False,
            explore=False,
            origin="chart",
        )
    return items, errors


async def _subgenre_wave(
    db_path,
    user_id: str,
    limit: int,
    *,
    leaf: str,
    actions: list[dict],
    history_data: dict,
    disliked: set[str],
    muted: set[str],
    exclude_ids: Iterable[str],
    moment,
    track_genres: bool = True,
    discover: bool = True,
) -> dict:
    """Явная волна по листу: только выбранный поджанр, без подмены чужими."""
    if leaf not in genres.LEAF_TO_UMBRELLA:
        raise catalog.CatalogError(f"Unknown subgenre: {leaf}")
    umbrella = genres.LEAF_TO_UMBRELLA[leaf]
    taste_artists, resolved = await _resolved_taste(db_path, actions)
    exclude = parse_exclude(exclude_ids)
    errors: list[Exception] = []
    pool: list[dict] = []
    selected: list[dict] = []
    for round_index in range(MAX_EXPANSION_ROUNDS):
        fresh, round_errors = await _subgenre_wave_fresh(
            db_path,
            leaf,
            umbrella,
            taste_artists,
            resolved,
            round_index,
            limit,
            discover=discover,
        )
        errors += round_errors
        pool = _merge_candidates(pool + fresh)
        _apply_effective_umbrellas(db_path, pool)
        matching = [
            item
            for item in pool
            if leaf in (item.get("leaves") or ())
        ]
        kept = _keep(matching, history_data, disliked, muted)
        if exclude:
            kept = [item for item in kept if str(item.get("id") or "") not in exclude]
        selected = _select_explicit(kept, limit)
        if len(selected) >= limit:
            break

    if track_genres:
        _enqueue_missing_genres(db_path, pool, selected=selected)
    if not selected and errors:
        raise catalog.CatalogError(str(errors[0]))
    tracks = _clean_tracks(selected)
    return {
        "tracks": tracks,
        "limit": limit,
        "seed": {
            "mode": "subgenre",
            "artists": [],
            "chart_used": any(track.get("origin") == "chart" for track in tracks),
            "tags": [leaf],
        },
    }


def _track_store_id(item: dict) -> str:
    raw = str(item.get("id") or "").strip()
    if not raw:
        return ""
    return raw if raw.startswith("tr_") else f"tr_{raw}"


def _annotate_track_genres(db_path, items: Iterable[dict]) -> None:
    """Per-track жанры поверх artist-fallback: свои строки главнее."""
    items_list = list(items)
    ids = [_track_store_id(item) for item in items_list]
    own = track_genre_store.own_genres_for_tracks(db_path, [item for item in ids if item])
    for item, track_id in zip(items_list, ids):
        data = own.get(track_id) if track_id else None
        if not data:
            continue
        leaves = list(data.get("leaves") or ())
        umbrellas = list(data.get("umbrellas") or ())
        if not leaves and not umbrellas:
            continue
        item["leaves"] = leaves
        item["umbrellas"] = umbrellas
        item["_genre_source"] = "track"


# Пул волны — сотни и тысячи кандидатов; складывать их все в очередь
# обогащения значит забить её на сутки вперёд и молотить yt-dlp без остановки.
# Сначала идут выбранные треки, затем ограниченный хвост пула.
ENRICH_QUEUE_CAP = 60


def _enqueue_missing_genres(
    db_path,
    items: Iterable[dict],
    *,
    selected: Iterable[dict] = (),
    limit: int = ENRICH_QUEUE_CAP,
) -> None:
    """Ставит в фон выбранные треки и верхушку пула без своих per-track жанров."""
    ordered: list[tuple[dict, int]] = []
    seen: set[str] = set()
    for priority, group in ((1, selected), (0, items)):
        for item in group:
            if not isinstance(item, dict):
                continue
            track_id = _track_store_id(item)
            if not track_id or track_id in seen:
                continue
            seen.add(track_id)
            ordered.append((item, priority))
    if not ordered:
        return
    own = track_genre_store.own_genres_for_tracks(
        db_path, [_track_store_id(item) for item, _ in ordered]
    )
    missing = [
        (item, priority)
        for item, priority in ordered
        if _track_store_id(item) not in own
    ]
    remaining = max(1, int(limit))
    batches: dict[int, list[dict]] = {1: [], 0: []}
    for item, priority in missing:
        if remaining <= 0:
            break
        batches[priority].append(item)
        remaining -= 1
    try:
        for priority in (1, 0):
            if batches[priority]:
                enrich.enqueue_tracks(db_path, batches[priority], priority=priority)
    except Exception as exc:  # noqa: BLE001 — очередь не должна ронять волну
        log.warning("очередь обогащения не пополнена: %s", type(exc).__name__)


async def _personal_wave(
    db_path,
    user_id: str,
    limit: int,
    actions: list[dict],
    history_data: dict,
    errors: list[Exception],
    exclude_ids: Iterable[str],
    disliked: set[str],
    muted: set[str],
    more: set[str],
    moment,
    *,
    track_genres: bool = True,
) -> dict | None:
    """Персональная волна по жанровому ядру. `None` — профиль пуст, нужен чарт."""
    base_taste = recommend.profile(actions, {})
    artist_weights = base_taste.get("artists") or {}
    positive_ids = sorted(
        (
            aid
            for aid, weight in artist_weights.items()
            if float(weight or 0.0) > 0.0
        ),
        key=lambda aid: (-float(artist_weights[aid]), aid),
    )
    if not positive_ids:
        return None

    top_ids = positive_ids[:MAX_TASTE_ARTISTS]
    names = _artist_names(db_path, positive_ids)
    resolved = await _resolve_genres(
        db_path, [(aid, names.get(aid, "")) for aid in top_ids]
    )
    # Остальные лайкнутые/слушанные артисты — только из свежего кэша жанров
    # (его наполняет фоновый `genres.liked_genres_loop`), без сети в запросе.
    for aid in positive_ids[len(top_ids):]:
        if aid in resolved:
            continue
        cached = genres.cached_genres(db_path, aid)
        if cached and cached.get("umbrellas"):
            resolved[aid] = cached
    umbrella_map = {
        aid: list(resolved.get(aid, {}).get("umbrellas") or ())
        for aid in positive_ids
        if resolved.get(aid, {}).get("umbrellas")
    }
    tags_by_track = None
    if track_genres:
        action_ids = [
            str(action.get("track_id"))
            for action in actions
            if action.get("track_id")
        ]
        own_actions = track_genre_store.own_genres_for_tracks(db_path, action_ids)
        tags_by_track = {
            track_id: list(data.get("umbrellas") or ())
            for track_id, data in own_actions.items()
            if data.get("umbrellas")
        } or None
    taste = recommend.profile(actions, umbrella_map, tags_by_track=tags_by_track)
    genre_shares = mix.soften_shares(taste.get("tags") or {})
    if not genre_shares:
        return None
    core_families = list(genre_shares)
    # Семена/объяснение: все смягчённые жанры; порядок — от большего веса.

    taste_artists = [
        {
            "id": aid,
            "name": names.get(aid, ""),
            "weight": float(artist_weights[aid]),
        }
        for aid in positive_ids
        if resolved.get(aid, {}).get("umbrellas")
    ]
    familiar = {bare_artist(artist) for artist in history_data.get("familiar_artists") or ()}
    session = _session_state(db_path, user_id, moment)
    exclude = parse_exclude(exclude_ids)
    recent_artists = _artists_of_tracks(db_path, exclude)
    history_data["favorites"] = _ordered_favorites(
        history_data.get("favorites") or [],
        _artist_last_played(db_path, user_id),
    )
    pool: list[dict] = []
    result = {
        "tracks": [],
        "deficits": {"core": 0, "new": 0, "explore": 0},
        "onboarding": False,
    }
    for round_index in range(MAX_EXPANSION_ROUNDS):
        fresh = await _genre_candidates_round(
            db_path,
            history_data,
            taste_artists,
            resolved,
            core_families,
            round_index,
            errors,
        )
        pool = _merge_candidates(pool + fresh)
        if track_genres:
            _annotate_track_genres(db_path, pool)
        filtered = _filter_personal(
            pool, history_data, disliked, muted, exclude, recent_artists
        )
        for item in filtered:
            if item.get("_explore"):
                continue
            artist_id = bare_artist(item.get("artist_id")) if item.get("artist_id") else ""
            if artist_id and artist_id in familiar:
                item["_fam"] = True
        scored = _score_genre_pool(
            filtered, taste, familiar, session, more, moment
        )
        result = mix.compose(
            scored,
            limit,
            core_families=core_families,
            family_shares=genre_shares,
        )
        deficits = result.get("deficits") or {}
        if not any(int(value or 0) > 0 for value in deficits.values()):
            break

    if track_genres:
        _enqueue_missing_genres(db_path, pool, selected=result.get("tracks") or [])
    tracks = _clean_tracks(result.get("tracks") or [])
    return {
        "tracks": tracks,
        "limit": limit,
        "seed": {
            "mode": "history",
            "artists": [],
            "chart_used": any(track.get("origin") == "chart" for track in tracks),
            "tags": list(core_families),
        },
    }


class WaveTrackNotFound(Exception):
    """Сид «Волны по треку» не найден ни в базе, ни в Deezer."""

    def __init__(self, track_id: str) -> None:
        self.track_id = str(track_id)
        super().__init__(f"Song not found: {track_id}")


async def _resolve_seed_track(db_path, raw_id: str) -> dict | None:
    """`tr_123` / `123` → карточка-сид трека (id, title, artist, artist_id).

    Сначала смотрим каталог: трек из библиотеки уже с нашим id и именем
    артиста. Если его там нет — спрашиваем Deezer `/track/<id>`; и в базе, и
    в Deezer должен быть артист, иначе радио не из чего строить.
    """
    value = str(raw_id or "").strip()
    if value.startswith("tr_"):
        value = value[3:]
    if not value.isdigit():
        return None

    with connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT t.id AS id, t.title AS title, t.artist_id AS artist_id,
                   ar.name AS artist
              FROM tracks t
              LEFT JOIN artists ar ON ar.id = t.artist_id
             WHERE t.id = ?
            """,
            (f"tr_{value}",),
        ).fetchone()
    if row is not None and row["artist_id"]:
        artist_id = bare_artist(row["artist_id"])
        if artist_id:
            return {
                "id": value,
                "title": row["title"] or "",
                "artist": row["artist"] or "",
                "artist_id": artist_id,
            }

    try:
        payload = await catalog.deezer(
            f"/track/{value}", {}, db_path, ttl=WAVE_CACHE_TTL
        )
    except catalog.CatalogError:
        return None
    if not isinstance(payload, dict) or not payload.get("id"):
        return None
    item = catalog.track_item(payload)
    artist_id = deezer_artist_id(item.get("artist_id")) or str(
        item.get("artist_id") or ""
    )
    if not artist_id:
        return None
    return {
        "id": str(item.get("id") or value),
        "title": item.get("title") or "",
        "artist": item.get("artist") or "",
        "artist_id": artist_id,
    }


async def _station_wave(
    db_path,
    user_id: str,
    station: str,
    limit: int,
    exclude_ids: Iterable[str],
) -> dict:
    """Бесконечная станция: тот же пул, что у полки, но с дозаправкой по кругу."""
    key = str(station or "").strip().lower()
    config = stations.STATIONS.get(key)
    if config is None:
        raise catalog.CatalogError(f"Unknown station: {key}")
    pool = await stations.station_pool(db_path, key)
    cards = _tracks(pool, "station")
    disliked = _disliked_tracks(db_path, user_id)
    muted, _more = artist_prefs.read_prefs(db_path, user_id)
    tracks = stations.select_station_tracks(
        cards,
        limit=limit,
        exclude_ids=parse_exclude(exclude_ids),
        disliked=disliked,
        muted=muted,
    )
    return {
        "tracks": tracks,
        "limit": limit,
        "seed": {
            "mode": "station",
            "station": key,
            "title": config["title"],
            "artists": [],
            "chart_used": False,
            "tags": [],
        },
    }


async def wave_for_user(
    db_path,
    user_id: str,
    limit: int = DEFAULT_LIMIT,
    *,
    seed_artist: str | None = None,
    seed_track: str | None = None,
    station: str | None = None,
    genre: str | None = None,
    subgenre: str | None = None,
    exclude_ids: Iterable[str] = (),
    track_genres: bool = True,
    now=None,
) -> dict:
    """Собирает волну для пользователя. Ошибка каталога — исключение, не пустота.

    Пустой список неотличим от «ничего не нашлось», а клиенту нужно знать, что
    Deezer не ответил: иначе он покажет «волна кончилась» вместо «попробуй позже».
    `station` — тематическая станция («Музыка для работы»): она не зависит от
    истории и не заканчивается, а идёт по кругу своего пула.
    """
    limit = max(1, min(int(limit), MAX_LIMIT))
    if station:
        return await _station_wave(db_path, user_id, station, limit, exclude_ids)
    moment = now or datetime.now(timezone.utc)

    history_data = read_history(db_path, user_id)
    actions = _actions(db_path, user_id, moment)
    tags_by_artist = _tags_by_artist(db_path)
    taste = recommend.profile(actions, tags_by_artist)
    session = _session_state(db_path, user_id, moment)
    muted, more = artist_prefs.read_prefs(db_path, user_id)
    disliked = _disliked_tracks(db_path, user_id)
    errors: list[Exception] = []
    if subgenre:
        return await _subgenre_wave(
            db_path,
            user_id,
            limit,
            leaf=subgenre,
            actions=actions,
            history_data=history_data,
            disliked=disliked,
            muted=muted,
            exclude_ids=exclude_ids,
            moment=moment,
            track_genres=track_genres,
        )
    if genre:
        return await _genre_wave(
            db_path,
            user_id,
            limit,
            umbrella=genre,
            actions=actions,
            history_data=history_data,
            disliked=disliked,
            muted=muted,
            exclude_ids=exclude_ids,
            moment=moment,
            track_genres=track_genres,
        )
    track_seed = None
    if seed_track:
        track_seed = await _resolve_seed_track(db_path, seed_track)
        if track_seed is None:
            raise WaveTrackNotFound(seed_track)
    requested_artist = deezer_artist_id(seed_artist)
    explicit = bool(requested_artist or track_seed)

    if not explicit:
        personal = await _personal_wave(
            db_path,
            user_id,
            limit,
            actions,
            history_data,
            errors,
            exclude_ids,
            disliked,
            muted,
            more,
            moment,
            track_genres=track_genres,
        )
        if personal is not None:
            if not personal["tracks"] and errors:
                raise catalog.CatalogError(str(errors[0]))
            return personal

    if track_seed:
        seeds = [
            {
                "id": track_seed["artist_id"],
                "name": track_seed["artist"],
                "from": "track",
            }
        ]
        mode = "track"
    else:
        seeds = _seed_rows(db_path, seed_artist, taste, session, history_data)
        mode = "artist" if explicit else "chart"
    if muted:
        seeds = [seed for seed in seeds if seed["id"] not in muted]
    if requested_artist and not track_seed:
        seeds = [seed for seed in seeds if seed["from"] == "request"] or seeds[:1]

    liked_ids: list[str] = []
    if explicit:
        seeds_for_candidates = seeds
    else:
        seeds_for_candidates = []
    candidates = await _candidates(db_path, seeds_for_candidates, errors, liked_ids)
    familiar = {bare_artist(artist) for artist in history_data["familiar_artists"]}
    exclude = parse_exclude(exclude_ids)
    if track_seed:
        exclude.add(str(track_seed["id"]))

    def rank(pool: list[dict]) -> list[dict]:
        kept = _keep(pool, history_data, disliked, muted)
        if exclude:
            kept = [item for item in kept if str(item.get("id") or "") not in exclude]
        scored = recommend.score_candidates(
            kept,
            taste,
            tags_by_artist,
            familiar_artists=familiar,
        )
        for item in scored:
            bonus = SEED_BONUS if item.get("origin") == "seed" else (NEW_BONUS if item.get("origin") == "new" else 0.0)
            if more and deezer_artist_id(item.get("artist_id")) in more:
                bonus += MORE_ARTIST_BONUS
            item["score"] = round(
                item["score"]
                + bonus
                + recommend.adjustment(session, item["artist_key"], item["tags"], moment),
                6,
            )
        return recommend.order_wave(
            scored,
            limit,
            max_per_artist=ARTIST_RADIO_PER_ARTIST if explicit else recommend.DEFAULT_PER_ARTIST,
        )

    tracks: list[dict] = []
    if explicit:
        tracks = rank(candidates)
    else:
        # Онбординг: жанрового профиля нет — только глобальный чарт.
        try:
            chart_tracks = _tracks(await _chart(db_path), "chart")
        except catalog.CatalogError as exc:
            errors.append(exc)
            chart_tracks = []
        if chart_tracks:
            tracks = rank(chart_tracks)

    if not tracks and errors:
        # Честная ошибка вместо пустого ответа: «Deezer недоступен» — это не «музыки нет».
        raise catalog.CatalogError(str(errors[0]))

    explanation = []
    if track_seed:
        try:
            seed_genres = await genres.artist_genres(
                db_path, track_seed["artist_id"], track_seed["artist"]
            )
            explanation = list(seed_genres.get("umbrellas") or [])
        except Exception as exc:  # noqa: BLE001 — жанры только для объяснения
            log.warning("жанры сид-трека: %s", type(exc).__name__)
            explanation = []
    elif explicit:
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
