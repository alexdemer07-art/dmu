"""Каталог: нормализация ответов Deezer и кэш. Без сети — фикстуры вместо HTTP."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import catalog
from app.config import Settings
from app.db import connect, init_db
from app.main import create_app

TRACK_RAW = {
    "id": 3135556,
    "title": "Harder, Better, Faster, Stronger",
    "title_short": "Harder, Better, Faster, Stronger",
    "title_version": "",
    "duration": 224,
    "explicit_lyrics": False,
    "preview": "https://cdns-preview-d.dzcdn.net/stream/x.mp3",
    "artist": {"id": 27, "name": "Daft Punk"},
    "album": {"id": 302127, "title": "Discovery", "cover_medium": "https://e-cdns-images.dzcdn.net/cover/500x500.jpg"},
}

CLEAN_TRACK_RAW = {
    "id": 1,
    "title": "Some Song",
    "title_short": "Some Song",
    "title_version": "(Clean)",
    "duration": 200,
    "explicit_lyrics": True,
    "preview": None,
    "artist": {"id": 5, "name": "Someone"},
    "album": {"id": 6, "title": "Some Album"},
}


def test_track_item_normalizes_fields():
    item = catalog.track_item(TRACK_RAW)
    assert item["id"] == "3135556"
    assert item["artist"] == "Daft Punk"
    assert item["album"] == "Discovery"
    assert item["duration"] == 224
    assert item["explicit"] is False
    assert item["cover"].endswith(".jpg")


def test_track_item_marks_explicit():
    assert catalog.track_item(CLEAN_TRACK_RAW)["explicit"] is True


def test_album_item_extracts_year():
    item = catalog.album_item(
        {
            "id": 302127,
            "title": "Discovery",
            "artist": {"id": 27, "name": "Daft Punk"},
            "nb_tracks": 14,
            "release_date": "2001-03-07",
            "cover_medium": "https://x/y.jpg",
        }
    )
    assert item["year"] == "2001"
    assert item["tracks"] == 14


def test_cache_roundtrip_and_ttl(tmp_path):
    db = tmp_path / "dmu.db"
    init_db(db)
    catalog.cache_put(db, "key", {"data": [1, 2, 3]})
    assert catalog.cache_get(db, "key") == {"data": [1, 2, 3]}
    # TTL 0 секунд — запись считается протухшей.
    assert catalog.cache_get(db, "key", ttl=0) is None


@pytest.fixture()
def client(tmp_path, secret_key):
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    return TestClient(create_app(settings))


def auth_params() -> dict:
    return {"u": "tester", "p": "secret", "v": "1.15.0", "c": "test", "f": "json"}


def test_search_endpoint_uses_catalog(client, monkeypatch):
    async def fake_search(db_path: Path, query: str, limit: int = 25) -> dict:
        assert query == "daft punk"
        return {"query": query, "tracks": [catalog.track_item(TRACK_RAW)], "albums": [], "artists": []}

    monkeypatch.setattr(catalog, "search", fake_search)

    response = client.get("/api/search", params={**auth_params(), "q": "  daft punk  "})
    body = response.json()
    assert body["query"] == "daft punk"
    assert body["tracks"][0]["artist"] == "Daft Punk"


def test_search_endpoint_requires_auth(client):
    # Без логина — «не хватает параметра», с неверным паролем — «неверный логин/пароль».
    assert client.get("/api/search", params={"q": "queen"}).json()["subsonic-response"]["error"]["code"] == 10
    assert (
        client.get("/api/search", params={**auth_params(), "p": "wrong"}).json()["subsonic-response"]["error"]["code"]
        == 40
    )


def test_search_endpoint_reports_catalog_failure(client, monkeypatch):
    async def boom(*args, **kwargs):
        raise catalog.CatalogError("Deezer unavailable: timeout")

    monkeypatch.setattr(catalog, "search", boom)

    response = client.get("/api/search", params={**auth_params(), "q": "queen"})
    assert response.json() == {"status": "failed", "error": "Deezer unavailable: timeout"}


# --- Поиск: без альбомов, транслит и релевантность ---------------------------

def test_latin_hint_transliterates_uppercase_cyrillic():
    assert catalog.latin_hint("Сектор Газа") == "sektor gaza"
    assert catalog.latin_hint("Крапива Джаз") == "krapiva jazz"


def _raw_track(track_id, title, album="Альбом", album_id=4, *, artist_id=92, artist="Linkin Park"):
    return {
        "id": track_id,
        "title": title,
        "title_short": title,
        "duration": 200,
        "explicit_lyrics": False,
        "preview": f"https://cdn/{track_id}.mp3",
        "artist": {"id": artist_id, "name": artist},
        "album": {"id": album_id, "title": album, "cover_medium": "https://cdn/cover.jpg"},
    }


@pytest.mark.anyio
async def test_search_does_not_search_or_expand_albums(tmp_path, monkeypatch):
    """Альбомы по названию не ищем: «Крапива» ВИЛЫ не заливает выдачу треками."""
    db = tmp_path / "dmu.db"
    init_db(db)

    vily = [
        _raw_track(1, "Крапива", "Крапива", 10, artist_id=50, artist="ВИЛЫ"),
        _raw_track(2, "Дождик", "Крапива", 10, artist_id=50, artist="ВИЛЫ"),
        _raw_track(3, "Млада", "Крапива", 10, artist_id=50, artist="ВИЛЫ"),
    ]
    krapiva_jazz = _raw_track(20, "Оливье", artist_id=71, artist="Krapiva Jazz")

    async def fake_deezer(path, params, db_path, *, ttl=600):
        if path == "/search/album" or path.startswith("/album/") or path.endswith("/albums"):
            raise AssertionError(f"поиск альбомов не должен вызываться: {path}")
        if path == "/search":
            return {"data": vily if params["q"] == "крапива" else [krapiva_jazz]}
        if path == "/search/artist":
            return {"data": []}
        raise AssertionError(f"неожиданный запрос к Deezer: {path}")

    monkeypatch.setattr(catalog, "deezer", fake_deezer)

    result = await catalog.search(db, "крапива", limit=25)

    assert result["albums"] == []
    assert {track["title"] for track in result["tracks"]} == {"Крапива", "Дождик", "Млада", "Оливье"}


@pytest.mark.anyio
async def test_search_cyrillic_ranks_translit_artist_above_garbage(tmp_path, monkeypatch):
    """«крапива джаз» → Krapiva Jazz первым, а не караоке из кириллической выдачи."""
    db = tmp_path / "dmu.db"
    init_db(db)

    karaoke = _raw_track(1, "Длинная ночь", artist_id=10, artist="Спокойная фортепианная музыка")
    krapiva_jazz = _raw_track(20, "Тепло сохрани", artist_id=71, artist="Krapiva Jazz")
    artist_raw = {"id": 71, "name": "Krapiva Jazz", "nb_album": 3, "nb_fan": 10, "picture_medium": "https://cdn/a.jpg"}

    async def fake_deezer(path, params, db_path, *, ttl=600):
        if path == "/search":
            return {"data": [karaoke] if params["q"] == "крапива джаз" else [karaoke, krapiva_jazz]}
        if path == "/search/artist":
            return {"data": [] if params["q"] == "крапива джаз" else [artist_raw]}
        raise AssertionError(f"неожиданный запрос к Deezer: {path}")

    monkeypatch.setattr(catalog, "deezer", fake_deezer)

    result = await catalog.search(db, "крапива джаз", limit=25)

    assert result["tracks"][0]["artist"] == "Krapiva Jazz"
    assert result["tracks"][0]["title"] == "Тепло сохрани"
    assert result["tracks"][1]["title"] == "Длинная ночь"


@pytest.mark.anyio
async def test_search_adds_matching_artist_from_tracks(tmp_path, monkeypatch):
    """`/search/artist` по krapiva не знает Krapiva Jazz — берём его из трека."""
    db = tmp_path / "dmu.db"
    init_db(db)

    krapiva_jazz = _raw_track(20, "Оливье", artist_id=71, artist="Krapiva Jazz")
    other_artist = _raw_track(21, "Крапива", artist_id=72, artist="ВИЛЫ")

    async def fake_deezer(path, params, db_path, *, ttl=600):
        if path == "/search":
            return {"data": [other_artist] if params["q"] == "крапива" else [krapiva_jazz]}
        if path == "/search/artist":
            return {"data": [{"id": 5, "name": "O Rappa"}] if params["q"] == "krapiva" else []}
        raise AssertionError(f"неожиданный запрос к Deezer: {path}")

    monkeypatch.setattr(catalog, "deezer", fake_deezer)

    result = await catalog.search(db, "крапива", limit=25)

    names = [artist["name"] for artist in result["artists"]]
    assert "Krapiva Jazz" in names, "исполнитель из совпавшего трека должен попасть в артистов"
    assert "O Rappa" not in names[: names.index("Krapiva Jazz")], "несовпавший мусор ниже"
    assert result["albums"] == []


@pytest.mark.anyio
async def test_search_prefers_artist_with_albums_over_empty_cyrillic_stub(tmp_path, monkeypatch):
    """«Сектор Газа» находит Sektor Gaza, а пустой дубль-заглушка не дублирует карточку."""
    db = tmp_path / "dmu.db"
    init_db(db)

    real = {"id": 3083691, "name": "Sektor Gaza", "nb_album": 16, "nb_fan": 122378,
            "picture_medium": "http://pic/real"}
    stub = {"id": 6459787, "name": "Сектор Газа", "nb_album": 0, "nb_fan": 846,
            "picture_medium": "http://pic/stub"}
    ex = {"id": 248537442, "name": "Сектор Газа EX", "nb_album": 2, "nb_fan": 263,
          "picture_medium": "http://pic/ex"}

    async def fake_deezer(path, params, db_path, *, ttl=600):
        if path == "/search":
            return {"data": []}
        if path == "/search/artist":
            if params["q"] == "Сектор Газа":
                return {"data": [ex, stub]}
            if params["q"] == "sektor gaza":
                return {"data": [real]}
            return {"data": []}
        raise AssertionError(f"неожиданный запрос к Deezer: {path}")

    monkeypatch.setattr(catalog, "deezer", fake_deezer)

    result = await catalog.search(db, "Сектор Газа", limit=25)
    artists = result["artists"]

    assert artists[0]["id"] == "3083691"
    assert artists[0]["albums"] == 16
    assert "6459787" not in [artist["id"] for artist in artists]
    assert artists[1]["id"] == "248537442"


@pytest.mark.anyio
async def test_search_queries_deezer_concurrently(tmp_path, monkeypatch):
    """Оригинал и транслит, треки и артисты уходят в Deezer параллельно."""
    import asyncio

    db = tmp_path / "dmu.db"
    init_db(db)

    started = 0
    gate = asyncio.Event()

    async def fake_deezer(path, params, db_path, *, ttl=600):
        nonlocal started
        started += 1
        if started >= 2:
            gate.set()
        await asyncio.wait_for(gate.wait(), timeout=1.0)
        return {"data": []}

    monkeypatch.setattr(catalog, "deezer", fake_deezer)

    result = await catalog.search(db, "крапива джаз", limit=25)
    assert result["tracks"] == []
    assert result["albums"] == []
    assert started == 4


@pytest.mark.anyio
async def test_search_partial_deezer_failure_keeps_rest(tmp_path, monkeypatch):
    """Один запрос к Deezer упал — остальные результаты не теряются."""
    db = tmp_path / "dmu.db"
    init_db(db)
    krapiva = _raw_track(20, "Оливье", artist_id=71, artist="Krapiva Jazz")

    async def fake_deezer(path, params, db_path, *, ttl=600):
        if path == "/search" and params["q"] == "krapiva jazz":
            return {"data": [krapiva]}
        if path == "/search":
            raise catalog.CatalogError("boom")
        return {"data": []}

    monkeypatch.setattr(catalog, "deezer", fake_deezer)

    result = await catalog.search(db, "крапива джаз", limit=25)
    assert [track["title"] for track in result["tracks"]] == ["Оливье"]


@pytest.mark.anyio
async def test_search_all_deezer_failure_raises(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)

    async def boom(path, params, db_path, *, ttl=600):
        raise catalog.CatalogError("Deezer down")

    monkeypatch.setattr(catalog, "deezer", boom)

    with pytest.raises(catalog.CatalogError):
        await catalog.search(db, "крапива", limit=25)


def test_get_album_fills_whole_tracklist_from_deezer(client, monkeypatch):
    """Экран альбома показывает весь треклист, а не только треки из выдачи поиска."""
    settings = client.app.state.settings
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_92', 'Linkin Park')")
        conn.execute(
            "INSERT INTO albums(id, artist_id, name) VALUES('al_100', 'ar_92', 'From Zero')"
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title) "
            "VALUES('tr_1001', 'al_100', 'ar_92', 'Album track 1')"
        )

    detail_tracks = [
        _raw_track(1000 + i, f"Album track {i}", "From Zero", 100) for i in range(1, 12)
    ]

    async def fake_deezer(path, params, db_path, *, ttl=600):
        assert path == "/album/100"
        return {
            "id": 100,
            "title": "From Zero",
            "release_date": "2024-11-15",
            "cover_medium": "https://cdn/cover.jpg",
            "tracks": {"data": detail_tracks},
        }

    monkeypatch.setattr(catalog, "deezer", fake_deezer)

    body = client.get("/rest/getAlbum.view", params={**auth_params(), "id": "al_100"}).json()
    album = body["subsonic-response"]["album"]

    assert album["songCount"] == 11
    assert [song["title"] for song in album["song"]] == [
        f"Album track {i}" for i in range(1, 12)
    ]
    assert [song["track"] for song in album["song"]] == list(range(1, 12))
    assert album["year"] == 2024


def test_get_album_falls_back_to_local_when_deezer_down(client, monkeypatch):
    """Deezer лёг — альбом показывает то, что уже успело сохраниться."""
    settings = client.app.state.settings
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_92', 'Linkin Park')")
        conn.execute(
            "INSERT INTO albums(id, artist_id, name) VALUES('al_100', 'ar_92', 'From Zero')"
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title) "
            "VALUES('tr_1001', 'al_100', 'ar_92', 'Album track 1')"
        )

    async def boom(*args, **kwargs):
        raise catalog.CatalogError("deezer down")

    monkeypatch.setattr(catalog, "deezer", boom)

    body = client.get("/rest/getAlbum.view", params={**auth_params(), "id": "al_100"}).json()
    album = body["subsonic-response"]["album"]
    assert album["songCount"] == 1
    assert album["song"][0]["title"] == "Album track 1"
