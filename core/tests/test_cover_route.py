"""`getCoverArt`: обложки из кэша сервера и только с домена каталога.

Кэш обложек — не роскошь: картинка должна приходить мгновенно, пока трек ещё
ищется в источнике. Но `id` приходит от клиента, поэтому «любой URL» здесь
означал бы открытый прокси картинок на VPS с 8 ГБ диска.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import covers
from app.config import Settings
from app.db import connect
from app.main import create_app
from app.routes import media

IMAGE = b"\xff\xd8\xff\xe0fake-jpeg"
COVER_URL = "https://e-cdns-images.dzcdn.net/images/cover/500x500.jpg"
ALBUM_ID = "al_1"


@pytest.fixture()
def client(tmp_path, secret_key) -> TestClient:
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    app = create_app(settings)
    with connect(settings.db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute(
            "INSERT INTO albums(id, artist_id, name, cover_art) VALUES(?, 'ar_1', 'Гранатовый', ?)",
            (ALBUM_ID, COVER_URL),
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title) VALUES('tr_1', ?, 'ar_1', 'Романс')",
            (ALBUM_ID,),
        )
        conn.execute("INSERT INTO albums(id, artist_id, name) VALUES('al_empty', 'ar_1', 'Без обложки')")
        # «Артисты» теперь личные — артист виден, если у пользователя есть его лайк.
        user_id = conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]
        conn.execute(
            "INSERT INTO likes(user_id, track_id) VALUES(?, 'tr_1')", (user_id,)
        )
    return TestClient(app, base_url="https://testserver")


@pytest.fixture()
def fetched(monkeypatch, tmp_path):
    """Подмена скачивания: в тестах нет ни сети, ни реального файла кэша."""
    path = tmp_path / "cached.img"
    path.write_bytes(IMAGE)
    calls: list[str] = []

    async def fake_get_or_fetch(cache_dir, url, max_bytes):
        calls.append(url)
        return path

    monkeypatch.setattr(covers, "get_or_fetch", fake_get_or_fetch)
    return calls


def auth() -> dict:
    return {"u": "tester", "p": "secret", "v": "1.15.0", "c": "test", "f": "json"}


def error_code(response) -> int:
    return response.json()["subsonic-response"]["error"]["code"]


def test_album_cover_goes_through_cache(client, fetched):
    response = client.get("/rest/getCoverArt", params={**auth(), "id": ALBUM_ID})

    assert response.status_code == 200
    assert response.content == IMAGE
    assert fetched == [COVER_URL]


def test_track_id_falls_back_to_album(client, fetched):
    response = client.get("/rest/getCoverArt", params={**auth(), "id": "tr_1"})

    assert response.status_code == 200
    assert fetched == [COVER_URL]


def test_artist_id_falls_back_to_their_album_cover(client, fetched):
    """У артиста своей обложки нет — берём обложку его альбома.

    Иначе список артистов был решёткой пустых плиток: клиент просил `ar_1`,
    сервер отвечал 70, и рисовать было нечего.
    """
    body = client.get("/rest/getArtists", params={**auth()}).json()
    artists = [
        artist
        for group in body["subsonic-response"]["artists"]["index"]
        for artist in group["artist"]
    ]
    assert artists[0]["coverArt"] == COVER_URL, "список должен отдавать обложку альбома"

    response = client.get("/rest/getCoverArt", params={**auth(), "id": "ar_1"})
    assert response.status_code == 200
    assert fetched == [COVER_URL]


def test_catalog_url_is_accepted_for_items_outside_library(client, fetched):
    """У треков волны нет альбома в базе, а обложку клиент просит по `coverArt`."""
    response = client.get("/rest/getCoverArt", params={**auth(), "id": COVER_URL})

    assert response.status_code == 200
    assert fetched == [COVER_URL]


def test_foreign_url_is_not_proxied(client, fetched):
    response = client.get(
        "/rest/getCoverArt", params={**auth(), "id": "https://evil.example/cover.jpg"}
    )

    assert response.status_code == 404
    assert fetched == [], "чужие адреса сервер качать не должен"


def test_plain_http_catalog_lookalike_is_rejected(client, fetched):
    """Схема важна: по http тот же хост подделать проще (DNS/прокси)."""
    url = "http://e-cdns-images.dzcdn.net/images/cover/500x500.jpg"
    response = client.get("/rest/getCoverArt", params={**auth(), "id": url})

    assert response.status_code == 404
    assert fetched == []


def test_missing_cover_is_404_not_a_cached_empty_image(client, fetched):
    """Промах обложки — 404, а не 200 с ошибкой внутри.

    Клиентские загрузчики картинок кэшируют любой 2xx: 200 с JSON превращался
    в навсегда «битую» плитку артиста, даже после того как сервер научился
    отдавать обложку.
    """
    response = client.get("/rest/getCoverArt", params={**auth(), "id": "al_empty"})

    assert response.status_code == 404


def test_cover_fetch_failure_falls_back_to_redirect(client, monkeypatch):
    async def failing_get_or_fetch(cache_dir, url, max_bytes):
        raise covers.CoverError("нет сети")

    monkeypatch.setattr(covers, "get_or_fetch", failing_get_or_fetch)
    response = client.get(
        "/rest/getCoverArt.view",
        params={**auth(), "id": ALBUM_ID},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert response.headers["location"] == COVER_URL


def test_catalog_cover_check_is_strict_about_host():
    assert media._catalog_cover(COVER_URL) is True
    assert media._catalog_cover("https://dzcdn.net/x.jpg") is True
    assert media._catalog_cover("https://notdzcdn.net/x.jpg") is False
    assert media._catalog_cover("https://evil.example/dzcdn.net/x.jpg") is False
    assert media._catalog_cover("http://e-cdns-images.dzcdn.net/x.jpg") is False
    assert media._catalog_cover("https:///no-host.jpg") is False
