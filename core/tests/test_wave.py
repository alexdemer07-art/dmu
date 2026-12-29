"""«Моя волна»: эвристика без сети и без модели.

Половина файла — чистые функции (фильтры, лимит на артиста, порядок): их можно
проверить до последней строчки. Вторая половина — маршруты, где Deezer подменён
фикстурой: живых запросов в тестах нет, они живут только в `scripts/smoke.py`.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import catalog, genres, wave
from app.config import Settings
from app.db import connect
from app.main import create_app
from app.security import load_key
from app.users import create_user

USER = "tester"
PASSWORD = "secret"


# --- чистые функции -------------------------------------------------------


def track(track_id: str, artist_id: str, artist: str, title: str) -> dict:
    return {
        "id": track_id,
        "artist_id": str(artist_id),
        "artist": artist,
        "title": title,
        "album_id": "1",
        "album": "Album",
        "duration": 200,
        "origin": "seed",
    }


def test_track_key_ignores_case_and_spaces():
    assert wave.track_key({"artist": "Daft  Punk", "title": " One More Time "}) == (
        "daft punk",
        "one more time",
    )


def test_deezer_artist_id_strips_library_prefix():
    assert wave.deezer_artist_id("ar_27") == "27"
    assert wave.deezer_artist_id("27") == "27"
    # Неизвестный артист из старых записей — не семя: `ar_unknown` в Deezer не ищется.
    assert wave.deezer_artist_id("ar_unknown") is None
    assert wave.deezer_artist_id(None) is None


def test_history_seeds_prefers_likes_and_dedupes():
    liked = [
        {"artist_id": "ar_27", "artist": "Daft Punk"},
        {"artist_id": "ar_27", "artist": "Daft Punk"},
        {"artist_id": "ar_unknown", "artist": "???"},
        {"artist_id": "ar_88", "artist": "Kavinsky"},
    ]
    played = [
        {"artist_id": "ar_88", "artist": "Kavinsky"},
        {"artist_id": "ar_99", "artist": "Justice"},
    ]

    seeds = wave.history_seeds(liked, played)

    assert [seed["id"] for seed in seeds] == ["27", "88", "99"]
    assert [seed["from"] for seed in seeds] == ["like", "like", "play"]


def test_history_seeds_caps_and_allows_empty_history():
    assert wave.history_seeds([], []) == []

    many = [{"artist_id": f"ar_{index}", "artist": f"a{index}"} for index in range(10)]
    assert len(wave.history_seeds(many, [])) == wave.MAX_SEEDS


def test_interleave_takes_one_track_per_artist_in_a_circle():
    buckets = [["a1", "a2"], ["b1"], ["c1", "c2"]]
    assert wave.interleave(buckets) == ["a1", "b1", "c1", "a2", "c2"]


def test_build_wave_limits_artist_to_two_and_keeps_them_apart():
    candidates = [
        track("a1", 1, "A", "one"),
        track("a2", 1, "A", "two"),
        track("a3", 1, "A", "three"),
        track("b1", 2, "B", "four"),
        track("b2", 2, "B", "five"),
        track("c1", 3, "C", "six"),
    ]

    result = wave.build_wave(candidates, limit=10)

    assert [item["id"] for item in result] == ["a1", "b1", "c1", "a2", "b2"]
    artists = [item["artist"] for item in result]
    assert all(left != right for left, right in zip(artists, artists[1:]))


def test_build_wave_hides_liked_and_recently_played():
    candidates = [
        track("t1", 1, "Daft Punk", "One More Time"),
        track("t2", 1, "Daft Punk", "Aerodynamic"),
        track("t3", 2, "Justice", "Genesis"),
    ]

    result = wave.build_wave(
        candidates,
        liked_keys={wave.track_key({"artist": "daft punk", "title": "one more time"})},
        played_keys={wave.track_key({"artist": "JUSTICE", "title": "genesis"})},
    )

    assert [item["id"] for item in result] == ["t2"]


def test_build_wave_dedupes_by_id_and_by_artist_title():
    duplicate_key = track("t9", 2, "Justice", "GENESIS")
    candidates = [
        track("t1", 1, "Daft Punk", "Aerodynamic"),
        track("t1", 1, "Daft Punk", "Aerodynamic"),
        track("t2", 2, "Justice", "Genesis"),
        duplicate_key,
    ]

    result = wave.build_wave(candidates)

    assert [item["id"] for item in result] == ["t1", "t2"]


def test_build_wave_fills_short_wave_with_chart():
    primary = [track("t1", 1, "Daft Punk", "Aerodynamic")]
    fallback = [
        track("c1", 5, "Chart One", "Hit"),
        track("c2", 6, "Chart Two", "Another Hit"),
    ]

    result = wave.build_wave(primary, limit=3, fallback=fallback)

    assert [item["id"] for item in result] == ["t1", "c1", "c2"]


def test_build_wave_is_empty_without_candidates():
    assert wave.build_wave([], limit=20) == []
    assert wave.build_wave([], limit=20, fallback=[]) == []


def test_build_wave_skips_broken_tracks():
    candidates = [{"id": None, "title": "no id"}, {"id": "x", "title": ""}, track("t1", 1, "A", "ok")]
    assert [item["id"] for item in wave.build_wave(candidates)] == ["t1"]


def test_to_song_uses_library_id_prefixes():
    song = wave.to_song(track("3135556", 27, "Daft Punk", "Aerodynamic"))

    # Те же префиксы, что у `api._save_wanted`: лайк из похожих не создаст второй трек.
    assert song["id"] == "tr_3135556"
    assert song["artistId"] == "ar_27"
    assert song["isDir"] is False
    assert song["type"] == "music"
    assert song["starred"] is None
    liked = wave.to_song(track("3135556", 27, "Daft Punk", "Aerodynamic"), starred=True)
    assert liked["starred"] is not None, "забытое любимое в волне должно быть с сердечком"


def test_wave_marks_liked_track_as_starred(client, monkeypatch):
    """«Забытое любимое» в волне приходит с заполненным сердечком."""
    liked_track = {
        "id": "10",
        "artist_id": "5",
        "artist": "Chart One",
        "title": "Hit",
        "album_id": "1010",
        "album": "Album",
        "duration": 200,
        "origin": "favorite",
        "favorite": True,
    }

    async def fake_wave(*args, **kwargs):
        return {"tracks": [liked_track], "seed": {}}

    monkeypatch.setattr(wave, "wave_for_user", fake_wave)
    with connect(client.app.state.settings.db_path) as conn:
        user_id = conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]
        conn.execute(
            "INSERT OR IGNORE INTO tracks(id, title) VALUES('tr_10', 'Hit')"
        )
        conn.execute(
            "INSERT INTO likes(user_id, track_id) VALUES(?, 'tr_10')", (user_id,)
        )

    body = client.get("/rest/wave", params={**auth(), "count": 5}).json()
    songs = body["subsonic-response"]["wave"]["song"]
    assert songs[0]["id"] == "tr_10"
    assert songs[0]["starred"] is not None


# --- волна против подменённого Deezer ------------------------------------


def raw_track(track_id: int, artist_id: int, artist: str, title: str) -> dict:
    return {
        "id": track_id,
        "title": title,
        "title_short": title,
        "title_version": "",
        "duration": 210,
        "explicit_lyrics": False,
        "preview": None,
        "artist": {"id": artist_id, "name": artist},
        "album": {"id": track_id + 1000, "title": "Album"},
    }


@pytest.fixture(autouse=True)
def no_listenbrainz(monkeypatch):
    """Волна в тестах не ходит в ListenBrainz: её вклад проверяется отдельно.

    Здесь важно поведение при пустом ответе — тогда работают только похожие из
    Deezer, и старые тесты проверяют ровно то, что проверяли.
    """

    async def empty(db_path, name, limit=5):
        return []

    monkeypatch.setattr(wave, "_similar_artists", empty)


@pytest.fixture(autouse=True)
def no_genre_background(monkeypatch):
    def fake_schedule(coro):
        coro.close()
        return None

    monkeypatch.setattr(genres, "_schedule", fake_schedule)


def fake_deezer(routes: dict, calls: list | None = None):
    """Подмена `catalog.deezer`: только объявленные пути, остальное — ошибка."""

    async def deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        if calls is not None:
            calls.append(path)
        if path not in routes:
            raise catalog.CatalogError(f"Deezer unavailable: {path}")
        payload = routes[path]
        if isinstance(payload, Exception):
            raise payload
        return payload

    return deezer


@pytest.fixture()
def settings(tmp_path, secret_key) -> Settings:
    return Settings(
        db_path=tmp_path / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )


@pytest.fixture()
def client(settings) -> TestClient:
    return TestClient(create_app(settings))


def auth() -> dict:
    return {"u": USER, "p": PASSWORD, "v": "1.15.0", "c": "test", "f": "json"}


def seed_library(db_path, *, liked=(), played=()) -> None:
    """Кладём артиста, треки и историю: волна читает её прямо из базы."""
    with connect(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO artists(id, name) VALUES('ar_27', 'Daft Punk')")
        conn.execute(
            "INSERT OR IGNORE INTO albums(id, artist_id, name) VALUES('al_27', 'ar_27', 'Discovery')"
        )
        for index, (title, liked_flag) in enumerate(liked):
            track_id = f"tr_like{index}"
            conn.execute(
                "INSERT OR REPLACE INTO tracks(id, album_id, artist_id, title) VALUES(?, 'al_27', 'ar_27', ?)",
                (track_id, title),
            )
            if liked_flag:
                conn.execute(
                    "INSERT OR IGNORE INTO likes(user_id, track_id) VALUES(?, ?)",
                    (conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"], track_id),
                )
        for index, title in enumerate(played):
            track_id = f"tr_play{index}"
            conn.execute(
                "INSERT OR REPLACE INTO tracks(id, album_id, artist_id, title) VALUES(?, 'al_27', 'ar_27', ?)",
                (track_id, title),
            )
            conn.execute(
                "INSERT INTO plays(user_id, track_id) VALUES(?, ?)",
                (conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"], track_id),
            )
            # Волна читает семена из журнала: там есть честные секунды, а не
            # просто факт «трек когда-то звучал».
            conn.execute(
                "INSERT INTO listens(user_id, track_id, seconds, completed, source) "
                "VALUES(?, ?, 120, 1, 'phone')",
                (conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"], track_id),
            )


@pytest.mark.anyio
async def test_wave_uses_own_likes_as_genre_profile(settings, monkeypatch):
    TestClient(create_app(settings))
    seed_library(settings.db_path, liked=[("One More Time", True)])
    with connect(settings.db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO artist_genres(artist_id, genres, source, fetched_at) "
            "VALUES('27', ?, 'deezer', datetime('now'))",
            (
                json.dumps(
                    {"leaves": ["Rock"], "umbrellas": ["Rock & Alternative"]}
                ),
            ),
        )

    routes = {
        "/chart/152/tracks": {"data": [raw_track(2, 27, "Daft Punk", "Aerodynamic")]},
        "/artist/27/top": {"data": []},
        "/artist/27/related": {"data": []},
        "/artist/27/albums": {"data": []},
        "/chart/0/tracks": {"data": []},
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(settings.db_path, owner_id(settings), 10)

    assert result["seed"]["mode"] == "history"
    assert result["seed"]["artists"] == []
    assert result["seed"]["tags"] == ["Rock & Alternative"]
    assert [item["artist"] for item in result["tracks"]] == ["Daft Punk"]


def owner_id(settings) -> str:
    with connect(settings.db_path) as conn:
        return conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]


@pytest.mark.anyio
async def test_wave_without_history_falls_back_to_chart(settings, monkeypatch):
    TestClient(create_app(settings))

    routes = {
        "/chart/0/tracks": {
            "data": [
                raw_track(10, 5, "Chart One", "Hit"),
                raw_track(11, 6, "Chart Two", "Another Hit"),
            ]
        }
    }
    calls: list[str] = []
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes, calls))

    result = await wave.wave_for_user(settings.db_path, owner_id(settings), 10)

    assert result["seed"]["mode"] == "chart"
    assert result["seed"]["artists"] == []
    assert [item["title"] for item in result["tracks"]] == ["Hit", "Another Hit"]
    # Истории нет — к артистам не ходим вовсе, только чарт.
    assert calls == ["/chart/0/tracks"]


@pytest.mark.anyio
async def test_wave_excludes_liked_and_recently_played(settings, monkeypatch):
    TestClient(create_app(settings))
    seed_library(
        settings.db_path,
        liked=[("One More Time", True)],
        played=["Aerodynamic"],
    )

    routes = {
        "/artist/27/related": {"data": []},
        "/artist/27/top": {
            "data": [
                raw_track(1, 27, "Daft Punk", "One More Time"),
                raw_track(2, 27, "Daft Punk", "Aerodynamic"),
                raw_track(4, 27, "Daft Punk", "Digital Love"),
            ]
        },
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(
        settings.db_path, owner_id(settings), 5, seed_artist="ar_27"
    )

    assert [item["title"] for item in result["tracks"]] == ["Digital Love"]


@pytest.mark.anyio
async def test_wave_survives_partial_catalog_failure(settings, monkeypatch):
    TestClient(create_app(settings))
    seed_library(settings.db_path, liked=[("One More Time", True)])

    routes = {
        "/artist/27/related": catalog.CatalogError("Deezer unavailable: timeout"),
        "/artist/27/top": {"data": [raw_track(4, 27, "Daft Punk", "Digital Love")]},
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(
        settings.db_path, owner_id(settings), 5, seed_artist="ar_27"
    )

    assert [item["title"] for item in result["tracks"]] == ["Digital Love"]


@pytest.mark.anyio
async def test_wave_labels_origins_when_one_artist_fails(settings, monkeypatch):
    """Упавшее семя не должно превращать похожие треки в «семена»."""
    TestClient(create_app(settings))
    seed_library(settings.db_path, liked=[("One More Time", True)])

    routes = {
        "/artist/27/related": {"data": [{"id": 88, "name": "Kavinsky"}]},
        "/artist/27/top": catalog.CatalogError("Deezer unavailable: timeout"),
        "/artist/88/top": {"data": [raw_track(3, 88, "Kavinsky", "Nightcall")]},
        "/chart/0/tracks": {"data": []},
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(
        settings.db_path, owner_id(settings), 5, seed_artist="ar_27"
    )

    assert [(item["artist"], item["origin"]) for item in result["tracks"]] == [
        ("Kavinsky", "similar")
    ]


@pytest.mark.anyio
async def test_wave_reports_catalog_failure_instead_of_empty(settings, monkeypatch):
    TestClient(create_app(settings))

    monkeypatch.setattr(
        catalog, "deezer", fake_deezer({}, [])  # любой путь — ошибка
    )

    with pytest.raises(catalog.CatalogError):
        await wave.wave_for_user(settings.db_path, owner_id(settings), 5)


@pytest.mark.anyio
async def test_wave_accepts_artist_anchor(settings, monkeypatch):
    TestClient(create_app(settings))

    routes = {
        "/artist/99/related": {"data": [{"id": 100, "name": "Similar"}]},
        "/artist/99/top": {"data": [raw_track(20, 99, "Anchor", "Song")]},
        "/artist/100/top": {"data": [raw_track(21, 100, "Similar", "Other")]},
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    result = await wave.wave_for_user(
        settings.db_path, owner_id(settings), 5, seed_artist="ar_99"
    )

    assert result["seed"]["mode"] == "artist"
    assert result["seed"]["artists"][0] == {"id": "99", "name": "", "from": "request"}
    assert [item["artist"] for item in result["tracks"]] == ["Anchor", "Similar"]


@pytest.mark.anyio
async def test_wave_ignores_another_users_history(settings, secret_key, monkeypatch):
    """Волна — личная: чужие лайки не должны быть её семенем."""
    app = create_app(settings)
    with connect(settings.db_path) as conn:
        bob = create_user(conn, load_key(secret_key), "bob", "bob-password")
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_27', 'Daft Punk')")
        conn.execute(
            "INSERT INTO albums(id, artist_id, name) VALUES('al_27', 'ar_27', 'Discovery')"
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title) "
            "VALUES('tr_like', 'al_27', 'ar_27', 'One More Time')"
        )
        owner = conn.execute("SELECT id FROM users WHERE id != ?", (bob.user_id,)).fetchone()["id"]
        conn.execute("INSERT INTO likes(user_id, track_id) VALUES(?, 'tr_like')", (owner,))

    calls: list[str] = []
    routes = {"/chart/0/tracks": {"data": [raw_track(10, 5, "Chart One", "Hit")]}}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes, calls))

    result = await wave.wave_for_user(settings.db_path, bob.user_id, 5)

    assert result["seed"]["mode"] == "chart"
    assert result["seed"]["artists"] == []
    # К артистам не ходили: у второго пользователя истории нет.
    assert calls == ["/chart/0/tracks"]


# --- маршруты -------------------------------------------------------------


def test_wave_endpoint_returns_catalog_tracks(client, monkeypatch):
    routes = {"/chart/0/tracks": {"data": [raw_track(10, 5, "Chart One", "Hit")]}}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    body = client.get("/api/wave", params={**auth(), "limit": 5}).json()

    assert body["seed"]["mode"] == "chart"
    assert body["tracks"][0]["artist"] == "Chart One"
    # Формат тот же, что у /api/search: клиент разбирает каталог одним кодом.
    assert body["tracks"][0]["source"] == "deezer"
    assert body["tracks"][0]["id"] == "10"


def test_wave_endpoint_requires_auth(client):
    body = client.get("/api/wave").json()
    assert body["subsonic-response"]["error"]["code"] == 10


def test_wave_endpoint_reports_catalog_failure(client, monkeypatch):
    monkeypatch.setattr(catalog, "deezer", fake_deezer({}))

    response = client.get("/api/wave", params=auth())

    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert "Deezer" in response.json()["error"]


def test_wave_endpoint_has_its_own_limit(client, monkeypatch):
    """Один клиент не должен выедать холодный кэш: на волну есть счётчик."""
    from app.limits import AttemptLimiter

    routes = {"/chart/0/tracks": {"data": [raw_track(10, 5, "Chart One", "Hit")]}}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))
    client.app.state.wave_limiter = AttemptLimiter(1, 300)

    first = client.get("/api/wave", params=auth()).json()
    second = client.get("/api/wave", params=auth()).json()

    assert first["tracks"]
    assert second["subsonic-response"]["error"]["code"] == 50


def test_similar_songs2_returns_song_list(client, monkeypatch):
    routes = {"/chart/0/tracks": {"data": [raw_track(10, 5, "Chart One", "Hit")]}}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    body = client.get("/rest/getSimilarSongs2", params={**auth(), "count": 5}).json()
    songs = body["subsonic-response"]["similarSongs2"]["song"]

    assert songs[0]["id"] == "tr_10"
    assert songs[0]["artistId"] == "ar_5"
    assert songs[0]["title"] == "Hit"


def test_similar_songs2_failure_is_subsonic_error(client, monkeypatch):
    monkeypatch.setattr(catalog, "deezer", fake_deezer({}))

    response = client.get("/rest/getSimilarSongs2", params=auth())
    body = response.json()["subsonic-response"]

    # Subsonic всегда отвечает 200, ошибка — внутри конверта.
    assert response.status_code == 200
    assert body["status"] == "failed"
    assert body["error"]["code"] == 0


# --- волна для бесконечного радио -----------------------------------------


def test_wave_endpoint_returns_song_list(client, monkeypatch):
    routes = {"/chart/0/tracks": {"data": [raw_track(10, 5, "Chart One", "Hit")]}}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    body = client.get("/rest/wave", params={**auth(), "count": 5}).json()
    songs = body["subsonic-response"]["wave"]["song"]

    assert songs[0]["id"] == "tr_10"
    assert songs[0]["title"] == "Hit"
    assert songs[0]["artistId"] == "ar_5"


def test_wave_requires_auth(client):
    body = client.get("/rest/wave").json()

    # Код 10 — та же дверь, что у `/api/wave`: сервер не подсказывает,
    # что именно не так с учётными данными.
    assert body["subsonic-response"]["error"]["code"] == 10


def test_wave_lands_tracks_in_catalog(client, monkeypatch):
    """Трек волны должен быть в `tracks`: иначе он не играет и не скробблится.

    Это и есть разница между «список песен» и «радио»: `/rest/stream` и
    `/rest/scrobble` ищут трек в каталоге, а карточки Deezer сами туда не
    попадают.
    """
    routes = {"/chart/0/tracks": {"data": [raw_track(10, 5, "Chart One", "Hit")]}}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    client.get("/rest/wave", params={**auth(), "count": 5})

    with connect(client.app.state.settings.db_path) as conn:
        row = conn.execute(
            "SELECT id, title FROM tracks WHERE id = 'tr_10'"
        ).fetchone()
        album = conn.execute("SELECT name FROM albums WHERE id = 'al_1010'").fetchone()
    assert row["title"] == "Hit"
    assert album["name"] == "Album"

    # Лайк не появился: прослушивание не должно наполнять библиотеку.
    with connect(client.app.state.settings.db_path) as conn:
        likes = conn.execute("SELECT COUNT(*) AS n FROM likes").fetchone()["n"]
    assert likes == 0


def test_scrobble_works_for_wave_track(client, monkeypatch):
    """После волны скробблинг пишет `plays` — на этом волна и учится."""
    routes = {"/chart/0/tracks": {"data": [raw_track(10, 5, "Chart One", "Hit")]}}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    client.get("/rest/wave", params={**auth(), "count": 5})
    body = client.get("/rest/scrobble", params={**auth(), "id": "tr_10"}).json()

    assert body["subsonic-response"]["status"] == "ok"
    with connect(client.app.state.settings.db_path) as conn:
        plays = conn.execute("SELECT track_id FROM plays").fetchall()
    assert [row["track_id"] for row in plays] == ["tr_10"]


def test_wave_stream_is_not_song_not_found(client, monkeypatch, no_server_source):
    """Стрим трека волны доходит до источника, а не падает на «нет в каталоге»."""
    routes = {"/chart/0/tracks": {"data": [raw_track(10, 5, "Chart One", "Hit")]}}
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    client.get("/rest/wave", params={**auth(), "count": 5})
    body = client.get("/rest/stream", params={**auth(), "id": "tr_10"}).json()
    message = body["subsonic-response"]["error"]["message"]

    assert "Song not found" not in message
    assert "Источник не найден" in message


def test_wave_seed_is_sent_to_deezer(client, monkeypatch):
    calls: list[str] = []
    routes = {
        "/artist/99/top": {"data": [raw_track(20, 99, "Anchor", "Song")]},
        "/chart/0/tracks": {"data": [raw_track(10, 5, "Chart One", "Hit")]},
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes, calls))

    body = client.get(
        "/rest/wave", params={**auth(), "seed": "ar_99", "count": 5}
    ).json()

    assert "/artist/99/top" in calls
    assert body["subsonic-response"]["wave"]["song"][0]["id"] == "tr_20"


def test_warm_resolves_upcoming_tracks(client, monkeypatch):
    """Прогрев: клиент отдаёт ids следующих треков, сервер резолвит их фоном."""
    from app.routes import player

    with connect(client.app.state.settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Artist')")
        conn.execute("INSERT INTO albums(id, artist_id, name) VALUES('al_1', 'ar_1', 'Album')")
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES('tr_1', 'al_1', 'ar_1', 'Track', 200)"
        )

    calls: list[str] = []
    monkeypatch.setattr(
        player.sources,
        "resolve",
        lambda *args, **kwargs: calls.append(args[1]) or None,
    )

    body = client.get("/rest/warm", params={**auth(), "ids": "tr_1,tr_404"}).json()

    assert body["subsonic-response"]["status"] == "ok"
    assert body["subsonic-response"]["warm"]["queued"] == 2
    # Неизвестный трек пропускаем: резолвить нечего, но и падать не за что.
    assert calls == ["tr_1"]


def test_warm_caps_the_queue(client, monkeypatch):
    """Прогрев не должен занимать ядро больше, чем на несколько треков."""
    from app.routes import player

    body = client.get(
        "/rest/warm",
        params={**auth(), "ids": ",".join(f"tr_{i}" for i in range(1, 16))},
    ).json()

    assert body["subsonic-response"]["warm"]["queued"] == player.WARM_LIMIT


def test_warm_stops_when_a_real_click_interrupts(client, monkeypatch):
    """Живой клик отменяет остаток прогрева: очередь за семафором — это тишина."""
    from app import sources
    from app.routes import player

    with connect(client.app.state.settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_9', 'Artist')")
        conn.execute("INSERT INTO albums(id, artist_id, name) VALUES('al_9', 'ar_9', 'Album')")
        for track_id in ("tr_91", "tr_92", "tr_93"):
            conn.execute(
                "INSERT INTO tracks(id, album_id, artist_id, title, duration) "
                "VALUES(?, 'al_9', 'ar_9', 'Track', 200)",
                (track_id,),
            )

    calls: list[str] = []

    def resolve(*args, **kwargs):
        calls.append(args[1])
        sources.abandon_warm()  # человек нажал «играть» посреди прогрева
        return None

    monkeypatch.setattr(player.sources, "resolve", resolve)
    client.get("/rest/warm", params={**auth(), "ids": "tr_91,tr_92,tr_93"})

    assert calls == ["tr_91"]


def test_persist_tracks_skips_non_numeric_ids(tmp_path):
    """Нечисловой id Deezer в каталог не заводим: `tr_abc` не разрешится."""
    from app.db import init_db

    db_path = tmp_path / "persist.db"
    init_db(db_path)

    saved = wave.persist_tracks(
        db_path,
        [
            {"id": "abc", "title": "Bogus"},
            {"id": "", "title": "Empty"},
            {"id": "7", "title": "Good", "artist": "A", "artist_id": "8"},
        ],
    )

    assert saved == {"7": "tr_7"}
    with connect(db_path) as conn:
        ids = [row["id"] for row in conn.execute("SELECT id FROM tracks")]
    assert ids == ["tr_7"]


def test_prune_plays_drops_old_rows(settings):
    TestClient(create_app(settings))
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'A')")
        conn.execute("INSERT INTO albums(id, artist_id, name) VALUES('al_1', 'ar_1', 'A')")
        conn.execute("INSERT INTO tracks(id, album_id, artist_id, title) VALUES('tr_1', 'al_1', 'ar_1', 'T')")
        user_id = conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]
        conn.execute(
            "INSERT INTO plays(user_id, track_id, played_at) VALUES(?, 'tr_1', datetime('now', '-400 days'))",
            (user_id,),
        )
        conn.execute(
            "INSERT INTO plays(user_id, track_id, played_at) VALUES(?, 'tr_1', datetime('now', '-1 days'))",
            (user_id,),
        )

    removed = wave.prune_plays(settings.db_path)

    assert removed == 1
    with connect(settings.db_path) as conn:
        left = conn.execute("SELECT COUNT(*) AS n FROM plays").fetchone()["n"]
    assert left == 1



def test_wave_start_filters_history_dislikes_and_muted_artists(client, settings):
    seed_library(settings.db_path, liked=[("A", True), ("B", False), ("C", False)], played=["D"])
    with connect(settings.db_path) as conn:
        user = conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]
        conn.execute("INSERT INTO dislikes(user_id,track_id) VALUES(?, 'tr_like2')", (user,))
    def songs():
        return client.get("/rest/waveStart", params=auth()).json()["subsonic-response"]["wave"]["song"]
    assert [s["title"] for s in songs()] == ["B"]
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artist_prefs VALUES(?, '27', 'mute', datetime('now'))", (user,))
    assert songs() == []


def test_wave_start_uses_local_chart_for_empty_account(client, settings):
    from app import charts
    tracks = [track(str(i), i, f"Artist {i}", f"Title {i}") for i in range(1, 7)]
    charts._store_snapshot(settings.db_path, "world", tracks, charts.msk_now())
    result = client.get("/rest/waveStart", params=auth()).json()["subsonic-response"]
    songs = result["wave"]["song"]
    assert len(songs) == 3
    with connect(settings.db_path) as conn:
        for song in songs:
            assert conn.execute("SELECT 1 FROM tracks WHERE id=?", (song["id"],)).fetchone()
