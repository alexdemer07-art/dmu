"""Поверхности каталога отдают канонический id и не плодят дубли.

Волна, альбом, артист и главная строят карточки сами, а старые alias-id
удалённых дублей всё ещё могут прийти от клиента с кэшем. Здесь проверяется,
что везде используется id канона, а alias разворачивается в него.
"""

from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from app import catalog, home, tracks, wave
from app.config import Settings
from app.db import connect, init_db
from app.main import create_app
from app.routes import media, player
from app.users import OWNER_ID

USER = "tester"
PASSWORD = "secret"

pytestmark = pytest.mark.anyio


@pytest.fixture()
def settings(tmp_path, secret_key) -> Settings:
    return Settings(
        db_path=tmp_path / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
        tunnel_url="http://127.0.0.1:8090",
    )


@pytest.fixture()
def client(settings) -> TestClient:
    return TestClient(create_app(settings))


def auth() -> dict:
    return {"u": USER, "p": PASSWORD, "v": "1.15.0", "c": "test", "f": "json"}


def card(track_id: str = "72079871", **overrides) -> tracks.TrackCard:
    data = {
        "id": track_id,
        "title": "Три полоски",
        "artist": "Animal ДжаZ",
        "artist_id": "1",
        "album": "Альбом",
        "album_id": "10",
        "duration": 263,
        "cover": "https://cover/canonical.jpg",
        "preview": "https://prev/canonical.mp3",
    }
    data.update(overrides)
    return tracks.TrackCard(**data)


def raw_card(track_id: str, **overrides) -> dict:
    data = {
        "id": track_id,
        "title": "Три полоски",
        "artist": "Animal ДжаZ",
        "artist_id": "1",
        "album": "Альбом",
        "album_id": "10",
        "duration": 263,
        "source": "deezer",
    }
    data.update(overrides)
    return data


def seed_canonical(db_path, *, alias: str | None = None, liked: bool = False) -> str:
    with connect(db_path) as conn:
        canonical = tracks.ensure_track(conn, card())
        if alias:
            conn.execute(
                "INSERT INTO track_aliases(alias_id, track_id) VALUES(?, ?)",
                (alias, canonical),
            )
        if liked:
            conn.execute(
                "INSERT INTO likes(user_id, track_id) VALUES(?, ?)",
                (OWNER_ID, canonical),
            )
    return canonical


def fake_deezer(routes: dict):
    async def deezer(path, params, db_path, *, ttl=catalog.CACHE_TTL_SECONDS):
        if path not in routes:
            raise catalog.CatalogError(f"Deezer unavailable: {path}")
        return routes[path]

    return deezer


def raw_deezer_track(track_id: int, title: str, *, artist_id: int = 1, artist: str = "Animal ДжаZ",
                     album_id: int = 10, album: str = "Альбом", duration: int = 200) -> dict:
    return {
        "id": track_id,
        "title": title,
        "title_short": title,
        "duration": duration,
        "explicit_lyrics": False,
        "preview": None,
        "artist": {"id": artist_id, "name": artist},
        "album": {"id": album_id, "title": album},
    }


# --- волна -----------------------------------------------------------------


def test_persist_tracks_maps_raw_ids_to_canonical(tmp_path):
    db_path = tmp_path / "dmu.db"
    init_db(db_path)
    seed_canonical(db_path)

    mapping = wave.persist_tracks(
        db_path,
        [
            raw_card(
                "1578279702",
                title="Три полоски (Remastered)",
                duration=231,
                album="Переиздание",
                album_id="20",
            ),
            raw_card(
                "429694692",
                title="Три полоски - Radio Edit",
                duration=263,
                album="Сингл",
                album_id="30",
            ),
            raw_card("777", title="Другая песня", artist="Другой", artist_id="2", duration=200),
        ],
    )

    assert mapping == {
        "1578279702": "tr_72079871",
        "429694692": "tr_72079871",
        "777": "tr_777",
    }
    with connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 2


def test_wave_endpoint_returns_canonical_liked_track_once(client, monkeypatch):
    db_path = client.app.state.settings.db_path
    canonical = seed_canonical(db_path, liked=True)

    async def fake_wave(*args, **kwargs):
        return {
            "tracks": [
                raw_card(
                    "1578279702",
                    title="Три полоски (Remastered)",
                    duration=231,
                    album="Переиздание",
                    album_id="20",
                ),
                raw_card(
                    "429694692",
                    title="Три полоски - Radio Edit",
                    duration=263,
                    album="Сингл",
                    album_id="30",
                ),
            ],
            "seed": {},
        }

    monkeypatch.setattr(wave, "wave_for_user", fake_wave)

    body = client.get("/rest/wave", params={**auth(), "count": 5}).json()
    songs = body["subsonic-response"]["wave"]["song"]

    assert len(songs) == 1, "одна песня в волне — один раз"
    assert songs[0]["id"] == canonical
    assert songs[0]["starred"], "лайкнутый канон приходит с заполненным сердечком"
    with connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 1


# --- альбом ----------------------------------------------------------------


def test_album_page_uses_opened_edition_order_with_canonical_metadata(client, monkeypatch):
    db_path = client.app.state.settings.db_path
    with connect(db_path) as conn:
        canonical = tracks.ensure_track(
            conn,
            card(
                "500",
                title="Песня",
                artist="Группа",
                artist_id="5",
                album="Старый альбом",
                album_id="50",
                duration=200,
                track_no=7,
            ),
        )
        conn.execute("UPDATE tracks SET year = 1999 WHERE id = ?", (canonical,))

    detail = {
        "id": 100,
        "title": "Новое издание",
        "release_date": "2024-05-01",
        "cover_medium": "https://cdn/cover.jpg",
        "artist": {"id": 5, "name": "Группа"},
        "tracks": {
            "data": [
                raw_deezer_track(
                    1001,
                    "Песня (Remastered)",
                    artist_id=5,
                    artist="Группа",
                    album_id=100,
                    album="Новое издание",
                    duration=201,
                ),
                raw_deezer_track(
                    1002,
                    "Вторая",
                    artist_id=5,
                    artist="Группа",
                    album_id=100,
                    album="Новое издание",
                    duration=180,
                ),
            ]
        },
    }

    async def fake_deezer_album(path, params, db_path, *, ttl=600):
        assert path == "/album/100"
        return detail

    monkeypatch.setattr(catalog, "deezer", fake_deezer_album)

    body = client.get("/rest/getAlbum", params={**auth(), "id": "al_100"}).json()
    album = body["subsonic-response"]["album"]
    songs = album["song"]

    assert album["name"] == "Новое издание"
    assert [song["id"] for song in songs] == [canonical, "tr_1002"]
    # Порядок — открытого издания, метаданные и id — канона (вариант «а»).
    assert songs[0]["title"] == "Песня"
    assert songs[0]["album"] == "Старый альбом"
    assert songs[0]["albumId"] == "al_50"
    assert songs[0]["track"] == 7
    assert songs[0]["year"] == 1999
    with connect(db_path) as conn:
        ids = {row["id"] for row in conn.execute("SELECT id FROM tracks")}
    assert ids == {canonical, "tr_1002"}


# --- артист ----------------------------------------------------------------


async def test_artist_top_returns_canonical_id_without_clone(client, monkeypatch):
    db_path = client.app.state.settings.db_path
    canonical = seed_canonical(db_path)

    routes = {
        "/artist/1": {"id": 1, "name": "Animal ДжаZ", "picture_medium": "http://pic/1"},
        "/artist/1/albums": {"data": []},
        "/artist/1/top": {
            "data": [
                raw_deezer_track(
                    1578279702,
                    "Три полоски (Remastered)",
                    duration=231,
                    album_id=20,
                    album="Переиздание",
                )
            ]
        },
        "/artist/1/related": {"data": []},
    }
    monkeypatch.setattr(catalog, "deezer", fake_deezer(routes))

    body = client.get("/api/artist/ar_1", params=auth()).json()
    assert body["status"] == "ok"
    assert [song["id"] for song in body["top"]] == [canonical]
    with connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 1


# --- главная ---------------------------------------------------------------


async def test_home_cached_shelves_resolve_alias_and_refresh_metadata(client, monkeypatch):
    db_path = client.app.state.settings.db_path
    canonical = seed_canonical(db_path, alias="tr_old")
    with connect(db_path) as conn:
        conn.execute(
            "UPDATE albums SET name = 'Канон-альбом' WHERE id = 'al_10'"
        )
        conn.execute(
            "UPDATE artists SET name = 'Канон-артист' WHERE id = 'ar_1'"
        )
        conn.execute(
            "UPDATE tracks SET title = 'Каноническое название', track_no = 3, year = 2020 "
            "WHERE id = ?",
            (canonical,),
        )

    catalog.cache_put(
        db_path,
        f"home:{OWNER_ID}",
        {
            "shelves": [
                {
                    "key": "chart",
                    "kind": "chart",
                    "genre": None,
                    "title": "Чарт",
                    "songs": [
                        {
                            "id": "tr_old",
                            "parent": "al_20",
                            "title": "Старое название",
                            "album": "Старый альбом",
                            "artist": "Старый артист",
                            "track": 1,
                            "year": 2001,
                            "duration": 200,
                            "coverArt": "al_20",
                            "albumId": "al_20",
                            "artistId": "ar_2",
                            "starred": None,
                        }
                    ],
                }
            ]
        },
    )

    async def boom(*args, **kwargs):
        raise AssertionError("кэш главной не должен ходить в Deezer")

    monkeypatch.setattr(catalog, "deezer", boom)

    result = await home.home_shelves(db_path, OWNER_ID)
    song = result["shelves"][0]["songs"][0]

    assert song["id"] == canonical
    assert song["title"] == "Каноническое название"
    assert song["album"] == "Канон-альбом"
    assert song["artist"] == "Канон-артист"
    assert song["track"] == 3
    assert song["year"] == 2020
    assert song["duration"] == 263
    assert song["coverArt"] == "al_10"
    assert song["albumId"] == "al_10"
    assert song["artistId"] == "ar_1"


# --- alias на старых id ----------------------------------------------------


def test_alias_resolves_in_get_song_scrobble_warm_and_availability(client, monkeypatch):
    db_path = client.app.state.settings.db_path
    canonical = seed_canonical(db_path, alias="tr_old", liked=True)

    song = client.get("/rest/getSong", params={**auth(), "id": "tr_old"}).json()
    assert song["subsonic-response"]["song"]["id"] == canonical
    assert song["subsonic-response"]["song"]["starred"]

    assert (
        client.get(
            "/rest/scrobble",
            params={**auth(), "id": "tr_old", "submission": "true"},
        ).json()["subsonic-response"]["status"]
        == "ok"
    )
    with connect(db_path) as conn:
        play_tracks = [row["track_id"] for row in conn.execute("SELECT track_id FROM plays")]
        listen_tracks = [row["track_id"] for row in conn.execute("SELECT track_id FROM listens")]
    assert play_tracks == [canonical]
    assert listen_tracks == [canonical]

    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO blobs(hash, size, suffix, duration) VALUES('h' || hex(randomblob(16)), 1234, 'mp3', 263)"
        )
        blob_hash = conn.execute("SELECT hash FROM blobs LIMIT 1").fetchone()["hash"]
        conn.execute(
            "INSERT INTO track_blobs(track_id, hash) VALUES(?, ?)", (canonical, blob_hash)
        )

    availability = client.get(
        "/api/track/tr_old/availability", params=auth()
    ).json()
    assert availability["track_id"] == canonical
    assert availability["available"] is True
    assert availability["hash"] == blob_hash

    calls: list[str] = []
    monkeypatch.setattr(
        player.sources,
        "resolve",
        lambda *args, **kwargs: calls.append(args[1]) or None,
    )
    client.get("/rest/warm", params={**auth(), "ids": f"tr_old,{canonical}"})
    assert calls == [canonical], "alias и канон в прогреве — один трек"


def test_stream_with_alias_goes_to_canonical_peer_file(client, monkeypatch):
    db_path = client.app.state.settings.db_path
    canonical = seed_canonical(db_path, alias="tr_old")
    endpoint = "https://peer.example:9100"
    tunnel = "http://127.0.0.1:8181"

    registered = client.post(
        "/api/network/register",
        params=auth(),
        json={"name": "pc", "endpoint": endpoint, "tunnel_url": tunnel},
    ).json()
    blob_hash = hashlib.sha256(b"alice-file").hexdigest()
    shared = client.post(
        f"/api/network/{registered['peer_id']}/have",
        params=auth(),
        headers={"x-peer-secret": registered["peer_secret"]},
        json={
            "blobs": [{"hash": blob_hash, "track_id": canonical}],
            "endpoint": endpoint,
            "full": True,
        },
    )
    assert shared.status_code == 200

    class _Upstream:
        status_code = 200
        headers = {"content-type": "audio/mpeg"}

        async def aiter_raw(self):
            yield b"ID3"

        async def aclose(self) -> None:
            return None

    class _Client:
        async def aclose(self) -> None:
            return None

    calls: list[tuple[str, str]] = []

    async def fake_open(tunnel_url: str, url_path: str, headers: dict[str, str]):
        calls.append((tunnel_url, url_path))
        return _Client(), _Upstream()

    monkeypatch.setattr(media, "_open_upstream", fake_open)

    response = client.get("/rest/stream.view", params={**auth(), "id": "tr_old"})

    assert response.status_code == 200
    assert response.content == b"ID3"
    assert calls == [(tunnel, f"/stream/{canonical}")]
