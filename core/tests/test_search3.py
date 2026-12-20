"""`/rest/search3`: поиск треков идёт в живой Deezer, а не только в локальной БД.

Раньше поиск был `LIKE` по `tracks`, где лежит лишь прослушанное; на новом
аккаунте это пусто. Теперь треки берутся из Deezer и заводятся в каталог, чтобы
их можно было сразу играть/скачивать (`song.id` = `tr_<deezer_id>`).
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import catalog, tracks
from app.catalog import CatalogError
from app.config import Settings
from app.db import connect
from app.main import create_app
from app.users import OWNER_ID

USER = "tester"
PASSWORD = "secret-pass"

DEEZER_TRACK = {
    "id": "123",
    "title": "Billie Jean",
    "artist": "Michael Jackson",
    "artist_id": "42",
    "album": "Thriller",
    "album_id": "7",
    "duration": 294,
    "explicit": False,
    "preview": "https://cdnt-preview.dzcdn.net/api/1/1/x.mp3",
    "cover": "https://e-cdns-images.dzcdn.net/images/cover/x.jpg",
    "source": "deezer",
}


def make_client(tmp_path, secret_key) -> tuple[TestClient, Settings]:
    settings = Settings(
        db_path=tmp_path / "data" / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    return TestClient(create_app(settings), base_url="https://testserver"), settings


def auth() -> dict:
    return {"u": USER, "p": PASSWORD, "v": "1.15.0", "c": "test", "f": "json"}


def test_search3_uses_deezer_and_persists_track(tmp_path, secret_key, monkeypatch):
    """Трек из Deezer попадает в ответ и в каталог под тем же id, что ждёт stream."""
    client, settings = make_client(tmp_path, secret_key)

    async def fake_search(_db_path, _query, limit=25):
        return {"query": "michael", "tracks": [DEEZER_TRACK], "albums": [], "artists": []}

    monkeypatch.setattr(catalog, "search", fake_search)

    body = client.get(
        "/rest/search3.view", params={**auth(), "query": "michael"}
    ).json()

    songs = body["subsonic-response"]["searchResult3"]["song"]
    assert songs, "поиск должен вернуть хотя бы один трек"
    assert songs[0]["id"] == "tr_123"
    assert songs[0]["title"] == "Billie Jean"
    assert songs[0]["artist"] == "Michael Jackson"
    assert body["subsonic-response"]["searchResult3"].get("album") == [], "поиск альбомов по названию убран"

    with connect(settings.db_path) as conn:
        row = conn.execute(
            "SELECT id, title FROM tracks WHERE id = 'tr_123'"
        ).fetchone()
    assert row is not None, "трек должен быть заведён, иначе stream его не найдёт"
    assert row["title"] == "Billie Jean"


def test_search3_shows_liked_canonical_for_another_deezer_id(tmp_path, secret_key, monkeypatch):
    """Импортированный лайкнутый трек находится по другому изданию Deezer: одно
    сердце, один результат, ни одной новой строки в `tracks`."""
    client, settings = make_client(tmp_path, secret_key)
    with connect(settings.db_path) as conn:
        canonical = tracks.ensure_track(
            conn,
            tracks.TrackCard(
                id="72079871",
                title="Три полоски",
                artist="Animal ДжаZ",
                artist_id="1",
                album="Альбом",
                album_id="10",
                duration=263,
                cover="https://cover/canonical.jpg",
                preview="https://prev/canonical.mp3",
            ),
        )
        conn.execute(
            "INSERT INTO likes(user_id, track_id) VALUES(?, ?)", (OWNER_ID, canonical)
        )

    async def fake_search(_db_path, _query, limit=25):
        return {
            "query": "три полоски",
            "tracks": [
                {
                    "id": "1578279702",
                    "title": "Три полоски (Remastered)",
                    "artist": "Animal ДжаZ",
                    "artist_id": "1",
                    "album": "Переиздание",
                    "album_id": "20",
                    "duration": 231,
                    "preview": "https://prev/clone.mp3",
                    "source": "deezer",
                },
                {
                    "id": "429694692",
                    "title": "Три полоски - Radio Edit",
                    "artist": "Animal ДжаZ",
                    "artist_id": "1",
                    "album": "Сингл",
                    "album_id": "30",
                    "duration": 263,
                    "source": "deezer",
                },
            ],
            "albums": [],
            "artists": [],
        }

    monkeypatch.setattr(catalog, "search", fake_search)

    body = client.get(
        "/rest/search3.view", params={**auth(), "query": "три полоски"}
    ).json()
    songs = body["subsonic-response"]["searchResult3"]["song"]

    assert len(songs) == 1
    assert songs[0]["id"] == canonical == "tr_72079871"
    assert songs[0]["title"] == "Три полоски"
    assert songs[0]["album"] == "Альбом"
    assert songs[0]["starred"], "сердечко должно быть заполнено"
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 1


def test_search3_with_empty_query_returns_the_library(tmp_path, secret_key):
    """Пустой запрос — это «вся библиотека»: экран «Треки» у клиентов так и просит.

    Баг 2026-12-01: при пустой строке сервер отдавал пустой список, и вкладка
    «Треки» была пустой даже когда в каталоге сотни треков.
    """
    client, settings = make_client(tmp_path, secret_key)
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute("INSERT INTO albums(id, artist_id, name) VALUES('al_1', 'ar_1', 'Альбом')")
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES('tr_1', 'al_1', 'ar_1', 'Романс', 205)"
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES('tr_2', 'al_1', 'ar_1', 'Выхода нет', 200)"
        )

    body = client.get("/rest/search3.view", params={**auth(), "query": ""}).json()
    songs = body["subsonic-response"]["searchResult3"]["song"]

    assert {s["id"] for s in songs} == {"tr_1", "tr_2"}
    assert songs[0]["artist"] == "Сплин"


def test_search3_empty_query_pages_with_song_offset(tmp_path, secret_key):
    """Вторая страница не повторяет первую: клиент просит по 200, но сервер обязан
    уважать songCount/songOffset, иначе «Треки» бесконечно крутят одно и то же."""
    client, settings = make_client(tmp_path, secret_key)
    with connect(settings.db_path) as conn:
        for index in range(3):
            conn.execute(
                "INSERT INTO tracks(id, title, created_at) VALUES(?, ?, ?)",
                (f"tr_{index}", f"Трек {index}", f"2026-12-01 10:00:0{index}"),
            )

    first = client.get(
        "/rest/search3.view", params={**auth(), "query": "", "songCount": 2, "songOffset": 0}
    ).json()["subsonic-response"]["searchResult3"]["song"]
    second = client.get(
        "/rest/search3.view", params={**auth(), "query": "", "songCount": 2, "songOffset": 2}
    ).json()["subsonic-response"]["searchResult3"]["song"]

    assert len(first) == 2
    assert len(second) == 1
    assert {s["id"] for s in first}.isdisjoint({s["id"] for s in second})


def test_search3_falls_back_to_local_on_deezer_error(tmp_path, secret_key, monkeypatch):
    """Deezer лёг — не 500, а поиск по тому, что уже есть в локальном каталоге."""
    client, settings = make_client(tmp_path, secret_key)
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute("INSERT INTO albums(id, artist_id, name) VALUES('al_1', 'ar_1', 'Альбом')")
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES('tr_9', 'al_1', 'ar_1', 'Романс', 205)"
        )

    async def boom(_db_path, _query, limit=25):
        raise CatalogError("deezer down")

    monkeypatch.setattr(catalog, "search", boom)

    body = client.get("/rest/search3.view", params={**auth(), "query": "Романс"}).json()
    songs = body["subsonic-response"]["searchResult3"]["song"]
    assert songs and songs[0]["id"] == "tr_9"


def test_search3_empty_query_returns_empty(tmp_path, secret_key, monkeypatch):
    """Пустой запрос не ходит в сеть и не падает."""
    client, _ = make_client(tmp_path, secret_key)

    async def should_not_run(*args, **kwargs):
        raise AssertionError("для пустого запроса Deezer трогать не нужно")

    monkeypatch.setattr(catalog, "search", should_not_run)

    body = client.get("/rest/search3.view", params={**auth(), "query": "  "}).json()
    assert body["subsonic-response"]["searchResult3"]["song"] == []
