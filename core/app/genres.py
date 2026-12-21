"""Жанры артистов для волны: справочник Demer и кэш `artist_genres`.

Два уровня нужны потому, что источники говорят с разной точностью. Deezer
чаще знает только широкий жанр альбома (`Rock`, `Electronic`, `Pop`) и не
различает Deep House и Tech House; MusicBrainz иногда даёт точный поджанр
(`deep house`, `phonk`, `post-punk`), но покрытие у него неровное. Поэтому
листья — конкретные поджанры, а зонтики — крупные семьи, по которым решается
«свой/чужой». Широкий тег Deezer кладётся только в зонтик, конкретный тег
MusicBrainz — в лист (и автоматически в его зонтик).

Здесь же живёт кэш: положительный ответ хранится месяц, пустой — сутки.
MusicBrainz волну не блокирует: если его ответа в кэше ещё нет, отдаём, что
знаем сейчас (сырые метки или пусто), а догрузку ставим фоном.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any, Iterable

from . import catalog, listenbrainz
from .db import connect

log = logging.getLogger("dmu.genres")

# --- справочник -------------------------------------------------------------

LEAVES: tuple[str, ...] = (
    "Pop",
    "Indie Pop",
    "Synth-pop / Electropop",
    "Hyperpop",
    "Afrobeats / Amapiano",
    "Reggaeton / Latin",
    "Reggae / Dub",
    "House",
    "Deep House",
    "Tech House",
    "Melodic Techno",
    "UK Garage / Breakbeat",
    "Drum & Bass",
    "Ambient",
    "Hip-Hop / Rap",
    "Trap",
    "Melodic Rap / Hookah Rap",
    "Phonk",
    "Lo-Fi Hip-Hop",
    "R&B / Soul",
    "Rock",
    "Indie Rock / Alternative",
    "Pop Punk",
    "Post-Punk",
    "Metal",
    "Jazz / Neoclassical",
    "Classical / Opera",
    "Chanson",
    "Folk / Acoustic",
    "Blues",
)

UMBRELLAS: tuple[str, ...] = (
    "Pop",
    "Electronic",
    "Hip-Hop & R&B",
    "Rock & Alternative",
    "Afro & Latin",
    "Jazz & Classical",
    "Chanson",
    "Folk & Acoustic",
    "Blues",
)

LEAF_TO_UMBRELLA: dict[str, str] = {
    "Pop": "Pop",
    "Indie Pop": "Pop",
    "Synth-pop / Electropop": "Pop",
    "Hyperpop": "Pop",
    "House": "Electronic",
    "Deep House": "Electronic",
    "Tech House": "Electronic",
    "Melodic Techno": "Electronic",
    "UK Garage / Breakbeat": "Electronic",
    "Drum & Bass": "Electronic",
    "Ambient": "Electronic",
    "Hip-Hop / Rap": "Hip-Hop & R&B",
    "Trap": "Hip-Hop & R&B",
    "Melodic Rap / Hookah Rap": "Hip-Hop & R&B",
    "Phonk": "Hip-Hop & R&B",
    "Lo-Fi Hip-Hop": "Hip-Hop & R&B",
    "R&B / Soul": "Hip-Hop & R&B",
    "Rock": "Rock & Alternative",
    "Indie Rock / Alternative": "Rock & Alternative",
    "Pop Punk": "Rock & Alternative",
    "Post-Punk": "Rock & Alternative",
    "Metal": "Rock & Alternative",
    "Afrobeats / Amapiano": "Afro & Latin",
    "Reggaeton / Latin": "Afro & Latin",
    "Reggae / Dub": "Afro & Latin",
    "Jazz / Neoclassical": "Jazz & Classical",
    "Classical / Opera": "Jazz & Classical",
    "Chanson": "Chanson",
    "Folk / Acoustic": "Folk & Acoustic",
    "Blues": "Blues",
}

# Deezer-жанры (id из `/genre`) для сборки пула по зонтикам. Афро-бит и
# шансона в списке Deezer нет — для них пул добирается артистами и похожими.
UMBRELLA_DEEZER_GENRES: dict[str, tuple[int, ...]] = {
    "Pop": (132,),
    "Electronic": (106, 113),
    "Hip-Hop & R&B": (116, 165, 169),
    "Rock & Alternative": (152, 85, 464),
    "Afro & Latin": (197, 144),
    "Jazz & Classical": (129, 98),
    "Chanson": (),
    "Folk & Acoustic": (466,),
    "Blues": (153,),
}

Spec = tuple[tuple[str, ...], tuple[str, ...]]


def _spec(leaf: str) -> Spec:
    return ((leaf,), ())


def _umbrella(name: str) -> Spec:
    return ((), (name,))


# Вес доверия источника жанров: структурный жанр альбома Deezer сильнее
# свободного тега YouTube, а community-жанры MusicBrainz — последний fallback.
# Хранится вместе с каждым evidence в `track_genres`, чтобы первичный лист/зонтик
# выбирался предсказуемо, а не по порядку прихода источников.
SOURCE_WEIGHTS: dict[str, float] = {
    "deezer": 1.0,
    "youtube": 0.4,
    "musicbrainz": 0.2,
}

# Не-жанровые корзины и шум свободных тегов: они не должны попадать в профиль.
_IGNORED_KEYS = frozenset(
    {
        "all",
        "films games",
        "kids",
        "african music",
        "asian music",
        "brazilian music",
        "indian music",
        "soundtrack",
        "score",
        "film score",
        "world music",
        "world",
        "seen live",
        "female vocalists",
        "male vocalists",
        "favourites",
        "favorites",
        "russian",
        "instrumental",
        "instrumental music",
        "vocal",
        # Частый шум тегов и заголовков YouTube (не жанр).
        "music",
        "official",
        "official video",
        "official audio",
        "official music video",
        "music video",
        "lyrics",
        "lyric video",
        "shorts",
        "short",
        "video",
        "audio",
        "clip",
        "премьера",
        "клип",
        "новинка",
        "новинки",
    }
)

# Широкие Deezer-жанры: только зонтик, поджанр не угадываем.
_DEEZER_EXACT: dict[str, Spec] = {
    "pop": _umbrella("Pop"),
    "dance pop": _spec("Pop"),
    "indie pop": _spec("Indie Pop"),
    "bedroom pop": _spec("Indie Pop"),
    "synth pop": _spec("Synth-pop / Electropop"),
    "synthpop": _spec("Synth-pop / Electropop"),
    "electropop": _spec("Synth-pop / Electropop"),
    "hyperpop": _spec("Hyperpop"),
    "afrobeats": _spec("Afrobeats / Amapiano"),
    "afrobeat": _spec("Afrobeats / Amapiano"),
    "amapiano": _spec("Afrobeats / Amapiano"),
    "reggaeton": _spec("Reggaeton / Latin"),
    "urbano latino": _spec("Reggaeton / Latin"),
    "reggae": _spec("Reggae / Dub"),
    "dub": _spec("Reggae / Dub"),
    "ska": _spec("Reggae / Dub"),
    "house": _spec("House"),
    "deep house": _spec("Deep House"),
    "tech house": _spec("Tech House"),
    "melodic techno": _spec("Melodic Techno"),
    "techno": _umbrella("Electronic"),
    "uk garage": _spec("UK Garage / Breakbeat"),
    "breakbeat": _spec("UK Garage / Breakbeat"),
    "drum and bass": _spec("Drum & Bass"),
    "drum n bass": _spec("Drum & Bass"),
    "dnb": _spec("Drum & Bass"),
    "ambient": _spec("Ambient"),
    "downtempo": _spec("Ambient"),
    "hip hop": _spec("Hip-Hop / Rap"),
    "rap": _spec("Hip-Hop / Rap"),
    "rap hip hop": _umbrella("Hip-Hop & R&B"),
    "r b": _umbrella("Hip-Hop & R&B"),
    "rnb": _umbrella("Hip-Hop & R&B"),
    "soul funk": _umbrella("Hip-Hop & R&B"),
    "soul": _spec("R&B / Soul"),
    "trap": _spec("Trap"),
    "melodic rap": _spec("Melodic Rap / Hookah Rap"),
    "hookah rap": _spec("Melodic Rap / Hookah Rap"),
    "phonk": _spec("Phonk"),
    "lo fi": _spec("Lo-Fi Hip-Hop"),
    "lo fi hip hop": _spec("Lo-Fi Hip-Hop"),
    "lofi": _spec("Lo-Fi Hip-Hop"),
    "rock": _umbrella("Rock & Alternative"),
    "alternative": _umbrella("Rock & Alternative"),
    "alternative rock": _umbrella("Rock & Alternative"),
    "indie rock": _spec("Indie Rock / Alternative"),
    "pop punk": _spec("Pop Punk"),
    "post punk": _spec("Post-Punk"),
    "metal": _spec("Metal"),
    "metalcore": _spec("Metal"),
    "jazz": _spec("Jazz / Neoclassical"),
    "classical": _spec("Classical / Opera"),
    "blues": _spec("Blues"),
    "folk": _spec("Folk / Acoustic"),
    "dance": _umbrella("Electronic"),
    "electro": _umbrella("Electronic"),
    "electronic": _umbrella("Electronic"),
    "electronica": _umbrella("Electronic"),
    "edm": _umbrella("Electronic"),
    "latin music": _umbrella("Afro & Latin"),
    "latin": _umbrella("Afro & Latin"),
}

# Свободные/курируемые жанры MusicBrainz: точные имена и синонимы.
_MB_EXACT: dict[str, Spec] = {
    "pop": _spec("Pop"),
    "dance pop": _spec("Pop"),
    "indie pop": _spec("Indie Pop"),
    "bedroom pop": _spec("Indie Pop"),
    "synth pop": _spec("Synth-pop / Electropop"),
    "synthpop": _spec("Synth-pop / Electropop"),
    "electropop": _spec("Synth-pop / Electropop"),
    "hyperpop": _spec("Hyperpop"),
    "glitchcore": _spec("Hyperpop"),
    "afrobeats": _spec("Afrobeats / Amapiano"),
    "afrobeat": _spec("Afrobeats / Amapiano"),
    "amapiano": _spec("Afrobeats / Amapiano"),
    "reggaeton": _spec("Reggaeton / Latin"),
    "urbano latino": _spec("Reggaeton / Latin"),
    "reggae": _spec("Reggae / Dub"),
    "dub": _spec("Reggae / Dub"),
    "ska": _spec("Reggae / Dub"),
    "house": _spec("House"),
    "deep house": _spec("Deep House"),
    "tech house": _spec("Tech House"),
    "melodic techno": _spec("Melodic Techno"),
    "techno": _umbrella("Electronic"),
    "uk garage": _spec("UK Garage / Breakbeat"),
    "breakbeat": _spec("UK Garage / Breakbeat"),
    "drum and bass": _spec("Drum & Bass"),
    "drum n bass": _spec("Drum & Bass"),
    "dnb": _spec("Drum & Bass"),
    "jungle": _spec("Drum & Bass"),
    "ambient": _spec("Ambient"),
    "downtempo": _spec("Ambient"),
    "hip hop": _spec("Hip-Hop / Rap"),
    "rap": _spec("Hip-Hop / Rap"),
    "хип хоп": _spec("Hip-Hop / Rap"),
    "рэп": _spec("Hip-Hop / Rap"),
    "trap": _spec("Trap"),
    "melodic rap": _spec("Melodic Rap / Hookah Rap"),
    "hookah rap": _spec("Melodic Rap / Hookah Rap"),
    "phonk": _spec("Phonk"),
    "drift phonk": _spec("Phonk"),
    "lo fi": _spec("Lo-Fi Hip-Hop"),
    "lo fi hip hop": _spec("Lo-Fi Hip-Hop"),
    "lofi": _spec("Lo-Fi Hip-Hop"),
    "instrumental hip hop": _spec("Lo-Fi Hip-Hop"),
    "r b": _spec("R&B / Soul"),
    "rnb": _spec("R&B / Soul"),
    "contemporary r b": _spec("R&B / Soul"),
    "soul": _spec("R&B / Soul"),
    "rock": _spec("Rock"),
    "classic rock": _spec("Rock"),
    "modern rock": _spec("Rock"),
    "hard rock": _spec("Rock"),
    "russian rock": _spec("Rock"),
    "indie rock": _spec("Indie Rock / Alternative"),
    "alternative": _spec("Indie Rock / Alternative"),
    "alternative rock": _spec("Indie Rock / Alternative"),
    "pop punk": _spec("Pop Punk"),
    "punk": _spec("Pop Punk"),
    "punk rock": _spec("Pop Punk"),
    "post punk": _spec("Post-Punk"),
    "coldwave": _spec("Post-Punk"),
    "metal": _spec("Metal"),
    "metalcore": _spec("Metal"),
    "heavy metal": _spec("Metal"),
    "jazz": _spec("Jazz / Neoclassical"),
    "neoclassical": _spec("Jazz / Neoclassical"),
    "contemporary jazz": _spec("Jazz / Neoclassical"),
    "classical": _spec("Classical / Opera"),
    "opera": _spec("Classical / Opera"),
    "orchestral": _spec("Classical / Opera"),
    "baroque": _spec("Classical / Opera"),
    "chanson": _spec("Chanson"),
    "russian chanson": _spec("Chanson"),
    "шансон": _spec("Chanson"),
    "folk": _spec("Folk / Acoustic"),
    "acoustic": _spec("Folk / Acoustic"),
    "singer songwriter": _spec("Folk / Acoustic"),
    "blues": _spec("Blues"),
    "electronic": _umbrella("Electronic"),
    "electronica": _umbrella("Electronic"),
    "edm": _umbrella("Electronic"),
    "electro": _umbrella("Electronic"),
    "dance": _umbrella("Electronic"),
    "latin": _umbrella("Afro & Latin"),
}

# Подстрочные правила для составных тегов вроде `russian rock` или
# `alternative metal`. Порядок важен: `post-punk` раньше `punk`, `trap` раньше
# `rap`, `hyperpop` раньше `pop`.
_MB_RULES: tuple[tuple[tuple[str, ...], Spec], ...] = (
    (("post punk", "postpunk", "coldwave"), _spec("Post-Punk")),
    (("pop punk",), _spec("Pop Punk")),
    (("punk",), _spec("Pop Punk")),
    (("melodic techno",), _spec("Melodic Techno")),
    (("techno",), _umbrella("Electronic")),
    (("deep house",), _spec("Deep House")),
    (("tech house",), _spec("Tech House")),
    (("house",), _spec("House")),
    (("drum and bass", "drum n bass", "dnb"), _spec("Drum & Bass")),
    (("uk garage", "breakbeat"), _spec("UK Garage / Breakbeat")),
    (("ambient", "downtempo"), _spec("Ambient")),
    (("lo fi", "lofi"), _spec("Lo-Fi Hip-Hop")),
    (("phonk",), _spec("Phonk")),
    (("trap",), _spec("Trap")),
    (("melodic rap", "hookah rap"), _spec("Melodic Rap / Hookah Rap")),
    (("hip hop",), _spec("Hip-Hop / Rap")),
    (("afrobeat", "amapiano"), _spec("Afrobeats / Amapiano")),
    (("reggaeton", "urbano latino"), _spec("Reggaeton / Latin")),
    (("reggae", "dub"), _spec("Reggae / Dub")),
    (("r b", "rnb"), _spec("R&B / Soul")),
    (("soul",), _spec("R&B / Soul")),
    (("hyperpop", "glitchcore"), _spec("Hyperpop")),
    (("synth pop", "synthpop", "electropop"), _spec("Synth-pop / Electropop")),
    (("indie pop", "bedroom pop"), _spec("Indie Pop")),
    (("dance pop",), _spec("Pop")),
    (("pop",), _spec("Pop")),
    (("indie rock", "alternative rock", "alternative"), _spec("Indie Rock / Alternative")),
    (("rock",), _spec("Rock")),
    (("metalcore", "metal"), _spec("Metal")),
    (("jazz", "neoclassical"), _spec("Jazz / Neoclassical")),
    (("classical", "opera", "orchestral", "baroque"), _spec("Classical / Opera")),
    (("chanson", "шансон"), _spec("Chanson")),
    (("folk", "acoustic", "singer songwriter"), _spec("Folk / Acoustic")),
    (("blues",), _spec("Blues")),
    (("rap", "рэп"), _spec("Hip-Hop / Rap")),
    (("latin",), _umbrella("Afro & Latin")),
    (("electronic", "electronica", "edm", "electro", "dance"), _umbrella("Electronic")),
)

# --- кэш и I/O --------------------------------------------------------------

GENRE_TTL = 30 * 24 * 3600
EMPTY_TTL = 24 * 3600
TAGS_TTL = 7 * 24 * 3600
ALBUM_LIMIT = 5
ALBUM_LIST_TTL = 24 * 3600
ALBUM_GENRE_TTL = 30 * 24 * 3600

_background_tasks: set[asyncio.Task] = set()


def _key(text: Any) -> str:
    flat = re.sub(r"[^\w\s]+", " ", str(text or "").casefold())
    return " ".join(flat.split())


def _empty() -> dict[str, list[str]]:
    return {"leaves": [], "umbrellas": []}


def _has(data: dict[str, list[str]] | None) -> bool:
    return bool(data and (data.get("leaves") or data.get("umbrellas")))


def _result(leaf_set: set[str], umbrella_set: set[str]) -> dict[str, list[str]]:
    leaves = {leaf for leaf in leaf_set if leaf in LEAF_TO_UMBRELLA}
    umbrellas = {name for name in umbrella_set if name in UMBRELLAS}
    for leaf in leaves:
        umbrellas.add(LEAF_TO_UMBRELLA[leaf])
    return {
        "leaves": [leaf for leaf in LEAVES if leaf in leaves],
        "umbrellas": [name for name in UMBRELLAS if name in umbrellas],
    }


def _merge(
    leaf_set: set[str], umbrella_set: set[str], spec: Spec
) -> None:
    leaves, umbrellas = spec
    leaf_set.update(leaves)
    umbrella_set.update(umbrellas)


def _has_token(key: str, token: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(token)}(?!\w)", key) is not None


def _mb_spec(key: str) -> Spec | None:
    if key in _MB_EXACT:
        return _MB_EXACT[key]
    for tokens, spec in _MB_RULES:
        if any(_has_token(key, token) for token in tokens):
            return spec
    return None


def normalize(
    names: Iterable[str] | str,
    *,
    source: str = "musicbrainz",
) -> dict[str, list[str]]:
    """Сырые жанры → `{"leaves": [...], "umbrellas": [...]}`.

    `source="deezer"` знает, что широкие жанры Deezer — это только зонтик;
    `source="musicbrainz"` (и сырые метки) раскладывает и конкретные поджанры.
    `source="youtube"` — строгое совпадение свободных тегов/маркеров названия
    ролика по словарю Demer (целые токены/фразы); шум вроде `official video`,
    `shorts`, годов и незнакомых слов не даёт жанра. Не-жанровые корзины
    (`Films/Games`, `Kids`, регионы, `seen live`) дают пустой результат.
    """
    if source not in SOURCE_WEIGHTS:
        raise ValueError(f"неизвестный источник жанров: {source!r}")
    if isinstance(names, str):
        names = [names]

    leaf_set: set[str] = set()
    umbrella_set: set[str] = set()
    for raw in names or ():
        if not isinstance(raw, str):
            continue
        key = _key(raw)
        if not key or key in _IGNORED_KEYS:
            continue
        if source == "deezer":
            if key in _DEEZER_EXACT:
                _merge(leaf_set, umbrella_set, _DEEZER_EXACT[key])
                continue
            # Незнакомое конкретное имя Deezer (например, `Indie Rock`)
            # раскладываем по правилам MusicBrainz, но широкие ключи уже
            # перехвачены таблицей выше.
            spec = _mb_spec(key)
        else:
            # YouTube и свободные метки идут по той же таблице, но матчинг
            # `_mb_spec` проверяет границы слов/фраз: подстрока «pop» внутри
            # «popular» или «rap» внутри «trap» жанром не считается.
            spec = _mb_spec(key)
        if spec is not None:
            _merge(leaf_set, umbrella_set, spec)
    return _result(leaf_set, umbrella_set)


def _decode(raw: Any) -> dict[str, list[str]]:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    leaves = data.get("leaves") or []
    umbrellas = data.get("umbrellas") or []
    leaf_set = {str(item) for item in leaves if isinstance(item, str)}
    umbrella_set = {str(item) for item in umbrellas if isinstance(item, str)}
    return _result(leaf_set, umbrella_set)


def _bare(value: Any) -> str:
    raw = str(value or "").strip()
    return raw[3:] if raw.startswith("ar_") else raw


def _store(
    db_path: Path,
    artist_id: str,
    data: dict[str, list[str]],
    source: str,
) -> None:
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO artist_genres(artist_id, genres, source, fetched_at) "
            "VALUES(?, ?, ?, datetime('now')) "
            "ON CONFLICT(artist_id) DO UPDATE SET genres = excluded.genres, "
            "source = excluded.source, fetched_at = excluded.fetched_at",
            (artist_id, json.dumps(data, ensure_ascii=False), source),
        )


def _read_row(db_path: Path, artist_id: str) -> dict | None:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT genres, source, fetched_at FROM artist_genres WHERE artist_id = ?",
            (artist_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def _ttl_for(source: str | None, data: dict[str, list[str]]) -> int:
    if not _has(data):
        return EMPTY_TTL
    if source in ("deezer", "musicbrainz"):
        return GENRE_TTL
    if source == "tags":
        return TAGS_TTL
    return EMPTY_TTL


def _is_fresh(db_path: Path, fetched_at: str, ttl: int) -> bool:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT ? > datetime('now', ?) AS fresh",
            (fetched_at, f"-{max(0, int(ttl))} seconds"),
        ).fetchone()
    return bool(row["fresh"])


async def _album_genre_names(db_path: Path, album_id: str) -> list[str]:
    try:
        payload = await catalog.deezer(
            f"/album/{album_id}", {}, db_path, ttl=ALBUM_GENRE_TTL
        )
    except catalog.CatalogError:
        return []
    genres = payload.get("genres")
    if isinstance(genres, dict):
        items = genres.get("data") or []
    elif isinstance(genres, list):
        items = genres
    else:
        items = []
    return [
        str(item["name"])
        for item in items
        if isinstance(item, dict) and item.get("name")
    ]


async def _deezer_genres(db_path: Path, artist_id: str) -> dict[str, list[str]]:
    """Жанры до пяти альбомов Deezer. Ошибка Deezer → пусто, не исключение."""
    try:
        albums = await catalog.deezer(
            f"/artist/{artist_id}/albums",
            {"limit": ALBUM_LIMIT},
            db_path,
            ttl=ALBUM_LIST_TTL,
        )
    except catalog.CatalogError:
        return _empty()

    raw_albums = albums.get("data") or [] if isinstance(albums, dict) else []
    album_ids: list[str] = []
    for album in raw_albums[:ALBUM_LIMIT]:
        if isinstance(album, dict) and album.get("id"):
            album_ids.append(str(album["id"]))
    if not album_ids:
        return _empty()

    results = await asyncio.gather(
        *(_album_genre_names(db_path, album_id) for album_id in album_ids),
        return_exceptions=True,
    )
    names: list[str] = []
    for result in results:
        if isinstance(result, list):
            names.extend(result)
    return normalize(names, source="deezer")


def _raw_tags(db_path: Path, artist_id: str) -> list[str]:
    tags = listenbrainz.read_tags(db_path, f"ar_{artist_id}")
    if not tags:
        tags = listenbrainz.read_tags(db_path, artist_id)
    return tags or []


def _schedule(coro) -> asyncio.Task | None:
    """Фоновая догрузка. В тестах подменяется, поэтому сеть не ждёт."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        return None
    task = loop.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


async def _refresh_from_musicbrainz(db_path: Path, artist_id: str, name: str) -> None:
    try:
        items = await listenbrainz.artist_genres(db_path, name)
    except Exception as exc:  # noqa: BLE001 — фон не должен падать от сбоя
        log.warning("жанры: MusicBrainz для %s не ответил: %s", artist_id, type(exc).__name__)
        return
    if items is None:
        return

    current = _read_row(db_path, artist_id)
    if current is not None and current["source"] == "deezer":
        return
    data = normalize(items, source="musicbrainz")
    if _has(data):
        _store(db_path, artist_id, data, "musicbrainz")
    elif current is None or current["source"] in ("pending", "none"):
        _store(db_path, artist_id, _empty(), "none")


async def artist_genres(db_path: Path, artist_id: str, name: str = "") -> dict[str, list[str]]:
    """Жанры артиста: листья и зонтики. Никогда не ждёт MusicBrainz.

    Порядок: свежий кэш → жанры альбомов Deezer → уже кэшированные жанры
    MusicBrainz → нормализованные сырые метки (`artist_tags`). Если жанров
    MusicBrainz ещё нет в кэше, догрузка уходит фоном; результат вызова —
    то, что известно прямо сейчас.
    """
    bare = _bare(artist_id)
    if not bare:
        return _empty()

    stale_data: dict[str, list[str]] | None = None
    row = _read_row(db_path, bare)
    if row is not None:
        cached = _decode(row["genres"])
        ttl = _ttl_for(row["source"], cached)
        if _is_fresh(db_path, row["fetched_at"], ttl):
            return cached
        if _has(cached):
            stale_data = cached

    deezer_data = await _deezer_genres(db_path, bare)
    if _has(deezer_data):
        _store(db_path, bare, deezer_data, "deezer")
        return deezer_data

    mb_cached = listenbrainz.cached_artist_genres(db_path, name)
    schedule_needed = bool(name and mb_cached is None)
    if mb_cached is not None:
        data = normalize(mb_cached, source="musicbrainz")
        if _has(data):
            _store(db_path, bare, data, "musicbrainz")
            return data

    tags = _raw_tags(db_path, bare)
    tag_data = normalize(tags, source="musicbrainz")
    if _has(tag_data):
        _store(db_path, bare, tag_data, "tags")
        if schedule_needed:
            _schedule(_refresh_from_musicbrainz(db_path, bare, name))
        return tag_data

    if mb_cached is not None:
        # MusicBrainz ответил валидно, жанров нет; меток тоже нет.
        _store(db_path, bare, _empty(), "none")
        return _empty()

    if stale_data is not None:
        if schedule_needed:
            _schedule(_refresh_from_musicbrainz(db_path, bare, name))
        return stale_data

    _store(db_path, bare, _empty(), "pending" if schedule_needed else "none")
    if schedule_needed:
        _schedule(_refresh_from_musicbrainz(db_path, bare, name))
    return _empty()


def cached_genres(db_path: Path, artist_id: str) -> dict[str, list[str]] | None:
    """Свежие жанры из кэша без сети; нет/протухло → None."""
    bare = _bare(artist_id)
    if not bare:
        return None
    row = _read_row(db_path, bare)
    if row is None:
        return None
    data = _decode(row["genres"])
    if not _is_fresh(db_path, row["fetched_at"], _ttl_for(row["source"], data)):
        return None
    return data


# Фоновый добор жанров для ВСЕХ лайкнутых артистов (всех пользователей):
# волне нужны жанры не только топ-12 вкуса, иначе сотни лайкнутых артистов
# не попадают в жанровые пулы. Идём медленно, чтобы не жечь квоту Deezer.
LIKED_GENRES_FIRST_DELAY = 15.0
LIKED_GENRES_INTERVAL = 6.0
LIKED_GENRES_IDLE = 300.0
LIKED_GENRES_BATCH = 4


def unresolved_liked_artists(
    db_path: Path, limit: int | None = None
) -> list[tuple[str, str]]:
    """Лайкнутые артисты всех пользователей без свежего кэша жанров."""
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT t.artist_id AS artist_id,
                   COALESCE(ar.name, '') AS name,
                   MAX(l.created_at) AS last_like
              FROM likes l
              JOIN tracks t ON t.id = l.track_id
              LEFT JOIN artists ar ON ar.id = t.artist_id
             WHERE t.artist_id IS NOT NULL
             GROUP BY t.artist_id
             ORDER BY last_like DESC, t.artist_id
            """
        ).fetchall()
    out: list[tuple[str, str]] = []
    for row in rows:
        bare = _bare(row["artist_id"])
        if not bare:
            continue
        cached = _read_row(db_path, bare)
        if cached is not None:
            data = _decode(cached["genres"])
            if _is_fresh(db_path, cached["fetched_at"], _ttl_for(cached["source"], data)):
                continue
        out.append((bare, str(row["name"] or "")))
        if limit is not None and len(out) >= max(0, int(limit)):
            break
    return out


async def resolve_liked_artists(db_path: Path, limit: int = LIKED_GENRES_BATCH) -> int:
    """Резолвит очередную пачку жанров лайкнутых артистов; возвращает число."""
    batch = unresolved_liked_artists(db_path, limit=limit)
    if not batch:
        return 0
    resolved = 0
    for bare, name in batch:
        try:
            await artist_genres(db_path, bare, name)
            resolved += 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — фон не должен падать
            log.warning("жанры: %s не получены в фоне: %s", bare, type(exc).__name__)
    return resolved


async def liked_genres_loop(
    db_path: Path,
    *,
    first_delay: float = LIKED_GENRES_FIRST_DELAY,
    interval: float = LIKED_GENRES_INTERVAL,
    idle: float = LIKED_GENRES_IDLE,
    batch: int = LIKED_GENRES_BATCH,
) -> None:
    """Фоновый добор жанров всех лайкнутых артистов; штатно отменяется."""
    await asyncio.sleep(first_delay)
    while True:
        try:
            done = await resolve_liked_artists(db_path, limit=batch)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("жанры: фоновый прогон не удался: %s", type(exc).__name__)
            done = 0
        try:
            await asyncio.sleep(interval if done else idle)
        except asyncio.CancelledError:
            raise


__all__ = [
    "ALBUM_GENRE_TTL",
    "ALBUM_LIMIT",
    "ALBUM_LIST_TTL",
    "EMPTY_TTL",
    "GENRE_TTL",
    "LEAVES",
    "LEAF_TO_UMBRELLA",
    "LIKED_GENRES_BATCH",
    "LIKED_GENRES_FIRST_DELAY",
    "LIKED_GENRES_IDLE",
    "LIKED_GENRES_INTERVAL",
    "SOURCE_WEIGHTS",
    "TAGS_TTL",
    "UMBRELLAS",
    "UMBRELLA_DEEZER_GENRES",
    "artist_genres",
    "cached_genres",
    "liked_genres_loop",
    "normalize",
    "resolve_liked_artists",
    "unresolved_liked_artists",
]
