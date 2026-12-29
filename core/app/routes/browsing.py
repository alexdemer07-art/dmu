"""Навигация: музыкальные папки, исполнители, альбомы, треки, жанры."""

from __future__ import annotations

import sqlite3
from typing import Iterable

from fastapi import APIRouter, BackgroundTasks, Depends, Request

from .. import catalog, charts, library, models, wave
from ..db import connect
from ..subsonic import SubsonicError, current_user, ok
from ..tracks import TrackCard, ensure_album, ensure_artist, ensure_track, resolve_track_id
from ..users import Principal

router = APIRouter()


def _db(request: Request) -> sqlite3.Connection:
    return connect(request.app.state.settings.db_path)


def _persist_album_detail(db_path, album_id: str, detail: dict) -> dict[str, str]:
    """Досоздаёт в каталоге все треки альбома из ответа Deezer.

    Возвращает отображение «сырой id трека Deezer → id канона»: если песня уже
    есть в другом издании, строка не дублируется, а страница альбома подставит
    канонический id и метаданные канона. Позиции берём из порядка ответа:
    отдельного поля в `/album` нет, но массив уже отсортирован. Существующие
    строки не теряют флаг «без цензуры» — `ensure_track` его не перезаписывает.
    """
    raw_date = str(detail.get("release_date") or "")
    year = int(raw_date[:4]) if raw_date[:4].isdigit() else None
    album_title = detail.get("title")
    cover = detail.get("cover_medium") or detail.get("cover")
    tracks = (detail.get("tracks") or {}).get("data") or []
    mapping: dict[str, str] = {}

    with connect(db_path) as conn:
        conn.execute(
            "UPDATE albums SET year = COALESCE(year, ?), cover_art = COALESCE(cover_art, ?) "
            "WHERE id = ?",
            (year, cover, album_id),
        )
        if year:
            conn.execute(
                "UPDATE tracks SET year = COALESCE(year, ?) WHERE album_id = ?",
                (year, album_id),
            )
        for index, raw in enumerate(tracks, start=1):
            artist = raw.get("artist") or {}
            raw_id = str(raw.get("id") or "")
            canonical = ensure_track(
                conn,
                TrackCard(
                    id=raw_id,
                    title=raw.get("title_short") or raw.get("title") or "",
                    artist=artist.get("name"),
                    artist_id=str(artist.get("id") or ""),
                    album=album_title,
                    album_id=str(detail.get("id") or ""),
                    duration=raw.get("duration"),
                    explicit=bool(raw.get("explicit_lyrics")),
                    cover=cover,
                    preview=raw.get("preview"),
                    year=year,
                    source="deezer",
                    track_no=raw.get("track_position") or index,
                    disc_no=raw.get("disk_number") or 1,
                ),
            )
            if raw_id:
                mapping[raw_id] = canonical
        if year:
            conn.execute(
                "UPDATE tracks SET year = COALESCE(year, ?) WHERE album_id = ?", (year, album_id)
            )
    return mapping


def _liked_ids(conn: sqlite3.Connection, user_id: str) -> set[str]:
    """Лайкнутое конкретным пользователем: звёздочка в ответе — его, не общая."""
    return {
        row["track_id"]
        for row in conn.execute("SELECT track_id FROM likes WHERE user_id = ?", (user_id,))
    }


@router.get("/getMusicFolders.view")
@router.get("/getMusicFolders")
def get_music_folders() -> object:
    return ok({"musicFolders": {"musicFolder": [{"id": "1", "name": "Music"}]}})


@router.get("/getArtists.view")
@router.get("/getArtists")
def get_artists(
    request: Request, user: Principal = Depends(current_user)
) -> object:
    """Личные артисты: только у кого есть лайкнутый трек пользователя."""
    rows = library.personal_artists(request.app.state.settings.db_path, user.user_id)

    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(models.index_letter(row["name"]), []).append(
            {
                "id": row["id"],
                "name": row["name"],
                # Обложки артиста у каталога нет (Deezer отдаёт картинку артиста
                # отдельным запросом), поэтому показываем обложку его альбома.
                # `None` — честно ничего: клиент нарисует заглушку, а не попросит
                # у getCoverArt несуществующий id артиста.
                "coverArt": row["cover_art"],
                "albumCount": row["album_count"],
            }
        )

    return ok(
        {
            "artists": {
                "ignoredArticles": "The El La Los Las Le Les",
                "index": [
                    {"name": letter, "artist": groups[letter]} for letter in sorted(groups)
                ],
            }
        }
    )


@router.get("/getArtist.view")
@router.get("/getArtist")
def get_artist(request: Request, id: str) -> object:
    with _db(request) as conn:
        artist_row = conn.execute(
            """
            SELECT id, name,
                   COALESCE(
                       cover_art,
                       (SELECT al2.cover_art FROM albums al2
                         WHERE al2.artist_id = artists.id AND al2.cover_art IS NOT NULL
                         ORDER BY al2.created_at DESC LIMIT 1)
                   ) AS cover_art,
                   created_at
            FROM artists WHERE id = ?
            """,
            (id,),
        ).fetchone()
        if artist_row is None:
            raise SubsonicError(70, f"Artist not found: {id}")

        album_rows = conn.execute(
            """
            SELECT al.id, al.name, al.year, al.artist_id, al.created_at,
                   ar.name AS artist_name,
                   COUNT(t.id) AS song_count,
                   COALESCE(SUM(t.duration), 0) AS total_duration
            FROM albums al
            LEFT JOIN artists ar ON ar.id = al.artist_id
            LEFT JOIN tracks t ON t.album_id = al.id
            WHERE al.artist_id = ?
            GROUP BY al.id
            ORDER BY al.year, al.name COLLATE NOCASE
            """,
            (id,),
        ).fetchall()

    albums = [
        {
            "id": row["id"],
            "name": row["name"],
            "artist": row["artist_name"],
            "artistId": row["artist_id"],
            "coverArt": row["id"],
            "songCount": row["song_count"],
            "duration": row["total_duration"],
            "created": row["created_at"],
            "year": row["year"],
        }
        for row in album_rows
    ]

    return ok({"artist": models.artist(artist_row, albums)})


@router.get("/getAlbum.view")
@router.get("/getAlbum")
async def get_album(
    request: Request, id: str, user: Principal = Depends(current_user)
) -> object:
    settings = request.app.state.settings
    album_sql = """
        SELECT al.id, al.name, al.year, al.artist_id, al.cover_art, al.created_at,
               ar.name AS artist_name
        FROM albums al
        LEFT JOIN artists ar ON ar.id = al.artist_id
        WHERE al.id = ?
    """
    with _db(request) as conn:
        album_row = conn.execute(album_sql, (id,)).fetchone()

    # Карточка из поиска заводит в базу только те треки, что попали в выдачу, а
    # альбом из дискографии Deezer может ещё не иметь строки локально. Тянем
    # детали альбома из Deezer (кэш 10 мин) и досоздаём строки/треки; настоящую
    # библиотеку это не ломает: `ensure_track` только дополняет.
    raw_id = id[3:] if id.startswith("al_") and id[3:].isdigit() else ""
    detail = None
    detail_map: dict[str, str] = {}
    if raw_id:
        if album_row is None:
            try:
                detail = await catalog.deezer(f"/album/{raw_id}", {}, settings.db_path)
            except catalog.CatalogError:
                detail = None
            if detail is not None:
                raw_artist = detail.get("artist") or {}
                title = detail.get("title") or "Unknown album"
                cover = detail.get("cover_medium") or detail.get("cover")
                raw_date = str(detail.get("release_date") or "")
                year = int(raw_date[:4]) if raw_date[:4].isdigit() else None
                with _db(request) as conn:
                    artist_local = ensure_artist(
                        conn,
                        str(raw_artist.get("id") or ""),
                        str(raw_artist.get("name") or "Unknown artist"),
                    )
                    ensure_album(conn, raw_id, artist_local, title, cover)
                    if year:
                        conn.execute(
                            "UPDATE albums SET year = COALESCE(year, ?) WHERE id = ?",
                            (year, id),
                        )
                with _db(request) as conn:
                    album_row = conn.execute(album_sql, (id,)).fetchone()
        else:
            try:
                detail = await catalog.deezer(f"/album/{raw_id}", {}, settings.db_path)
            except catalog.CatalogError:
                detail = None
        if detail is not None:
            detail_map = _persist_album_detail(settings.db_path, id, detail)

    if album_row is None:
        raise SubsonicError(70, f"Album not found: {id}")

    with _db(request) as conn:
        album_row = conn.execute(album_sql, (id,)).fetchone()
        ordered_ids: list[str] = []
        if detail is not None and detail_map:
            seen_canonical: set[str] = set()
            for raw in (detail.get("tracks") or {}).get("data") or []:
                canonical = detail_map.get(str(raw.get("id") or ""))
                if canonical is None or canonical in seen_canonical:
                    continue
                seen_canonical.add(canonical)
                ordered_ids.append(canonical)
        if ordered_ids:
            marks = ",".join("?" for _ in ordered_ids)
            rows = conn.execute(
                """
                SELECT t.*, al.name AS album_name, ar.name AS artist_name, al.year AS album_year
                FROM tracks t
                LEFT JOIN albums al ON al.id = t.album_id
                LEFT JOIN artists ar ON ar.id = t.artist_id
                WHERE t.id IN (%s)
                """
                % marks,
                ordered_ids,
            ).fetchall()
            by_id = {row["id"]: row for row in rows}
            # Порядок открытого издания — из ответа Deezer, метаданные и id —
            # канона (вариант «а»): чужое издание не показывает клон.
            track_rows = [by_id[track_id] for track_id in ordered_ids if track_id in by_id]
        else:
            track_rows = conn.execute(
                """
                SELECT t.*, al.name AS album_name, ar.name AS artist_name, al.year AS album_year
                FROM tracks t
                LEFT JOIN albums al ON al.id = t.album_id
                LEFT JOIN artists ar ON ar.id = t.artist_id
                WHERE t.album_id = ?
                ORDER BY t.disc_no, t.track_no, t.title COLLATE NOCASE
                """,
                (id,),
            ).fetchall()
        liked = _liked_ids(conn, user.user_id)

    songs = [models.child(row, row["id"] in liked) for row in track_rows]
    return ok({"album": models.album(album_row, songs)})


@router.get("/getSong.view")
@router.get("/getSong")
def get_song(request: Request, id: str, user: Principal = Depends(current_user)) -> object:
    with _db(request) as conn:
        canonical = resolve_track_id(conn, id)
        row = conn.execute(
            """
            SELECT t.*, al.name AS album_name, ar.name AS artist_name, al.year AS album_year
            FROM tracks t
            LEFT JOIN albums al ON al.id = t.album_id
            LEFT JOIN artists ar ON ar.id = t.artist_id
            WHERE t.id = ?
            """,
            (canonical,),
        ).fetchone()
        if row is None:
            raise SubsonicError(70, f"Song not found: {id}")
        liked = row["id"] in _liked_ids(conn, user.user_id)

    return ok({"song": models.child(row, liked)})


@router.get("/getGenres.view")
@router.get("/getGenres")
def get_genres() -> object:
    # Жанры появятся вместе с тегами; пустой список клиент переживает.
    return ok({"genres": {"genre": []}})


@router.get("/getSimilarSongs2.view")
@router.get("/getSimilarSongs2")
async def get_similar_songs2(
    request: Request,
    id: str = "",
    count: int = 20,
    user: Principal = Depends(current_user),
) -> object:
    """Похожие треки — это наша «Моя волна» в формате списка песен.

    Tempus спрашивает метод с карточки артиста, поэтому `id` уходит в волну
    якорем: если это наш артист каталога (`ar_<deezer id>`), семя берём из него,
    а историю пользователя добавляем рядом. Ошибка каталога остаётся ошибкой
    Subsonic (HTTP 200 + `failed`), а не пустым списком: «Deezer недоступен» и
    «похожего нет» — разные вещи.
    """
    result = await _wave_result(
        request, user, max(1, min(count, wave.MAX_LIMIT)), seed_artist=id
    )
    return ok({"similarSongs2": {"song": result["songs"]}})


@router.get("/waveStart")
def wave_start(request: Request, user: Principal = Depends(current_user)) -> object:
    """До трёх треков из локального каталога, без обращения к внешним сервисам."""
    limiter = getattr(request.app.state, "wave_limiter", None)
    if limiter is not None and not limiter.allow(user.user_id):
        raise SubsonicError(50, wave.LIMIT_MESSAGE)
    path = request.app.state.settings.db_path
    home = catalog.cache_get(path, f"home:{user.user_id}", ttl=6 * 3600) or {}
    ids = [
        song["id"] for shelf in home.get("shelves", [])
        if shelf.get("kind") in ("genre", "new_releases")
        for song in shelf.get("songs", [])[:8] if song.get("id")
    ][:60]
    # Для нового аккаунта есть дневные снимки чартов. Регистрируем только
    # небольшой пул, чтобы не держать SQLite на всей подборке.
    if not ids:
        cards = charts.read_chart(path, "world")[:6] + charts.read_chart(path, "russia")[:6]
        ids = list(wave.persist_tracks(path, cards).values())
    with connect(path) as conn:
        ids = [resolve_track_id(conn, song_id) for song_id in ids]
        marks = ",".join("?" for _ in ids) or "NULL"
        rows = conn.execute(
            f"""
            WITH preferred(id) AS (
                SELECT t.artist_id FROM likes l JOIN tracks t ON t.id=l.track_id WHERE l.user_id=?1
                UNION SELECT 'ar_' || artist_id FROM artist_prefs WHERE user_id=?1 AND mode='more'
                UNION SELECT t.artist_id FROM listens l JOIN tracks t ON t.id=l.track_id
                    WHERE l.user_id=?1 AND l.completed=1 AND l.played_at>datetime('now','-30 days')
            ), pool(id) AS (
                SELECT id FROM tracks WHERE artist_id IN (SELECT id FROM preferred)
                UNION SELECT id FROM tracks WHERE id IN ({marks})
            )
            SELECT t.*, ar.name AS artist_name, al.name AS album_name,
                   t.artist_id IN (SELECT id FROM preferred) AS familiar
              FROM pool JOIN tracks t ON t.id=pool.id
              LEFT JOIN artists ar ON ar.id=t.artist_id
              LEFT JOIN albums al ON al.id=t.album_id
             WHERE NOT EXISTS (SELECT 1 FROM dislikes WHERE user_id=?1 AND track_id=t.id)
               AND NOT EXISTS (SELECT 1 FROM likes WHERE user_id=?1 AND track_id=t.id)
               AND NOT EXISTS (SELECT 1 FROM artist_prefs WHERE user_id=?1 AND mode='mute'
                               AND 'ar_' || artist_id=t.artist_id)
               AND t.id NOT IN (
                   SELECT track_id FROM listens WHERE user_id=?1 AND track_id IS NOT NULL
                       AND played_at>datetime('now','-14 days')
                   UNION SELECT track_id FROM plays WHERE user_id=?1 AND played_at>datetime('now','-14 days')
               )
             ORDER BY EXISTS (SELECT 1 FROM source_streams s WHERE s.track_id=t.id
                       AND (s.expires_at IS NULL OR s.expires_at>datetime('now','+1 minute'))) DESC,
                      familiar DESC, random() LIMIT 3
            """,
            (user.user_id, *ids),
        ).fetchall()
    return ok({"wave": {"song": [models.child(row, False) for row in rows]}})


@router.get("/wave.view")
@router.get("/wave")
async def my_wave(
    request: Request,
    count: int = wave.DEFAULT_LIMIT,
    seed: str = "",
    seed_track: str = "",
    station: str = "",
    genre: str = "",
    subgenre: str = "",
    id: str = "",
    exclude: str = "",
    track_genres: bool = True,
    user: Principal = Depends(current_user),
) -> object:
    """«Волна» для бесконечного радио: список песен в Subsonic-форме.

    Отдельный метод, а не `getSimilarSongs2`, потому что у волны свой смысл:
    клиент просит её без артиста (по истории), с `seed` — явный «радио
    артист», с `seed_track` — «Волна по треку», со `station` — бесконечную
    станцию («work» — «Музыка для работы»). `exclude` — id треков, которые
    нельзя повторять в следующем куске. `id` принимаем как синоним `seed`: так
    клиенту не надо помнить два имени одного поля.
    """
    result = await _wave_result(
        request,
        user,
        max(1, min(count, wave.MAX_LIMIT)),
        seed_artist=seed or id,
        seed_track=seed_track,
        station=station,
        genre=genre,
        subgenre=subgenre,
        exclude_ids=wave.parse_exclude(exclude),
        track_genres=track_genres,
    )
    # `seed` — это объяснение волны: режим, артисты и жанровые метки. Без него
    # клиент показывает «волну» без причины, а человек не понимает, почему ему
    # подсунули именно это.
    return ok({"wave": {"song": result["songs"], "seed": result["seed"]}})


@router.get("/warm.view")
@router.get("/warm")
def warm(
    request: Request,
    background: BackgroundTasks,
    ids: str = "",
    priority: str = "",
    user: Principal = Depends(current_user),
) -> object:
    """Прогрев ссылок для треков, которые клиент сыграет следующими.

    Клиент знает очередь волны заранее, поэтому «следующий» резолвится, пока
    играет текущий: холодный поиск — это 4–13 секунд тишины, кэш — сотая
    секунды. Ответ уходит сразу, работа идёт фоном и уступает настоящим кликам.

    `ids` — список через запятую. Больше `player.WARM_LIMIT` не берём: на одном
    ядре прогрев иначе съел бы процессор у того самого прослушивания.
    """
    from . import player  # внутри функции: `player` импортирует `media`, а та — этот пакет

    track_ids = [part.strip() for part in (ids or "").split(",") if part.strip()]
    track_ids = track_ids[: player.WARM_LIMIT]
    if track_ids:
        background.add_task(
            player.warm_ids, request.app.state.settings, track_ids,
            upcoming=priority == "next", epoch=player.sources.warm_epoch(),
        )
    return ok({"warm": {"queued": len(track_ids)}})


async def _wave_result(
    request: Request,
    user: Principal,
    limit: int,
    *,
    seed_artist: str = "",
    seed_track: str = "",
    station: str = "",
    genre: str = "",
    subgenre: str = "",
    exclude_ids: Iterable[str] = (),
    track_genres: bool = True,
) -> dict:
    """Волна → карточки `Child` и объяснение (`seed`).

    Порядок важен: сначала `persist_tracks`, потом карточки. Иначе клиент
    получил бы песни, на которые `/rest/stream` и `scrobble` отвечают кодом 70
    «Song not found» — то есть волну, которая не играет и ничему не учится.
    """
    limiter = getattr(request.app.state, "wave_limiter", None)
    if limiter is not None and not limiter.allow(user.user_id):
        raise SubsonicError(50, wave.LIMIT_MESSAGE)

    db_path = request.app.state.settings.db_path
    try:
        result = await wave.wave_for_user(
            db_path,
            user.user_id,
            limit,
            seed_artist=seed_artist or None,
            seed_track=seed_track or None,
            station=station or None,
            genre=genre or None,
            subgenre=subgenre or None,
            exclude_ids=exclude_ids,
            track_genres=track_genres,
        )
    except wave.WaveTrackNotFound as exc:
        raise SubsonicError(70, str(exc)) from None
    except catalog.CatalogError as exc:
        raise SubsonicError(0, str(exc)) from None

    mapping = wave.persist_tracks(db_path, result["tracks"])
    canonical_ids = [
        mapping.get(str(track.get("id")), f"tr_{track.get('id')}")
        for track in result["tracks"]
    ]
    liked = wave.liked_track_ids(db_path, user.user_id, canonical_ids)
    years = wave.years_for(db_path, canonical_ids)
    songs: list[dict] = []
    seen_ids: set[str] = set()
    for track, canonical_id in zip(result["tracks"], canonical_ids):
        # Разные карточки Deezer могут свестись к одному канону: песня в волне
        # должна встретиться один раз.
        if canonical_id in seen_ids:
            continue
        seen_ids.add(canonical_id)
        songs.append(
            wave.to_song(
                track,
                starred=canonical_id in liked,
                canonical_id=canonical_id,
                year=years.get(canonical_id),
            )
        )
    return {
        "songs": songs,
        "seed": result.get("seed") or {},
    }


