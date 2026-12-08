"""Импорт: разбор строк, подбор в каталоге, постановка в очередь, Яндекс Музыка."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import catalog, importer, yandex
from app.config import Settings
from app.db import connect
from app.main import create_app

TRACK = {
    "id": "3135556",
    "title": "Harder, Better, Faster, Stronger",
    "artist": "Daft Punk",
    "artist_id": "27",
    "album": "Discovery",
    "album_id": "302127",
    "duration": 224,
    "cover": "https://x/c.jpg",
    "preview": "https://x/p.mp3",
}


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


def auth() -> dict:
    return {"u": "tester", "p": "secret", "v": "1.15.0", "c": "test", "f": "json"}


# --- разбор строк ---------------------------------------------------------


def test_parse_handles_all_separators():
    text = "\n".join(
        [
            "Daft Punk - One More Time",
            "Сплин – Романс",
            "Кино — Группа крови",
            "Nirvana\tSmells Like Teen Spirit",
            "Radiohead|Creep",
        ]
    )
    lines = importer.parse_text(text)
    assert [line.artist for line in lines] == ["Daft Punk", "Сплин", "Кино", "Nirvana", "Radiohead"]
    assert lines[1].title == "Романс"
    assert lines[4].title == "Creep"


def test_parse_skips_junk_and_duplicates():
    text = """
    # мой плейлист
    1. Queen - Bohemian Rhapsody
    Queen - Bohemian Rhapsody
    простослово
    - без артиста
    без названия -
    Queen - Bohemian Rhapsody
    """
    lines = importer.parse_text(text)
    assert len(lines) == 1
    assert lines[0].artist == "Queen"


def test_parse_keeps_dash_inside_title():
    lines = importer.parse_text("AC/DC - Back in Black - Live")
    assert lines[0].artist == "AC/DC"
    assert lines[0].title == "Back in Black - Live"


def test_parse_empty_input():
    assert importer.parse_text("") == []
    assert importer.parse_text(None) == []


# --- подбор в каталоге ----------------------------------------------------


@pytest.mark.anyio
async def test_resolve_picks_best_match(tmp_path, monkeypatch):
    calls = []

    async def fake_search(db_path, query, limit=25):
        calls.append(query)
        return {
            "tracks": [
                {"id": "1", "title": "Harder Better Faster Stronger (Live)", "artist": "Daft Punk Tribute", "explicit": False},
                {"id": "2", "title": "Harder, Better, Faster, Stronger", "artist": "Daft Punk", "explicit": False},
                {"id": "3", "title": "Something Else", "artist": "Daft Punk", "explicit": False},
            ]
        }

    monkeypatch.setattr(catalog, "search", fake_search)
    lines = importer.parse_text("Daft Punk - Harder, Better, Faster, Stronger")
    results = await importer.resolve(tmp_path / "dmu.db", lines)

    assert results[0]["matched"] is True
    assert results[0]["track"]["id"] == "2"
    assert calls == ["Daft Punk Harder, Better, Faster, Stronger"]


@pytest.mark.anyio
async def test_resolve_reports_not_found(tmp_path, monkeypatch):
    async def fake_search(db_path, query, limit=25):
        return {"tracks": [{"id": "9", "title": "Совсем другое", "artist": "Кто-то"}]}

    monkeypatch.setattr(catalog, "search", fake_search)
    results = await importer.resolve(
        tmp_path / "dmu.db", importer.parse_text("Nirvana - Smells Like Teen Spirit")
    )
    assert results[0]["matched"] is False


# --- постановка в очередь через API --------------------------------------


def test_commit_creates_tracks_and_single_job(client):
    body = {"tracks": [TRACK]}
    first = client.post("/api/import/commit", params=auth(), json=body).json()
    assert first["added"] == 1
    assert first["queued"] == 1

    second = client.post("/api/import/commit", params=auth(), json=body).json()
    assert second["queued"] == 1, "повторный импорт не должен плодить задания"

    likes = client.get("/api/likes", params=auth()).json()["tracks"]
    assert len(likes) == 1


def test_parse_endpoint_reports_skipped(client):
    body = {"text": "Artist - Title\nмусор без разделителя\nДругой - Трек"}
    result = client.post("/api/import/parse", params=auth(), json=body).json()
    assert result["total"] == 2


def test_resolve_endpoint_matches_through_catalog(client, monkeypatch):
    async def fake_search(db_path, query, limit=25):
        return {"tracks": [{"id": "1", "title": "Романс", "artist": "Сплин", "explicit": False}]}

    monkeypatch.setattr(catalog, "search", fake_search)
    body = {"text": "Сплин - Романс", "limit": 5}
    result = client.post("/api/import/resolve", params=auth(), json=body).json()

    # Клиент по ссылке (Android/desktop) считает ответ без `status` отказом.
    assert result["status"] == "ok"
    assert result["matched"] == 1
    assert result["not_found"] == 0
    assert result["results"][0]["track"]["id"] == "1"


def test_resolve_endpoint_needs_parseable_lines(client):
    body = {"text": "без разделителя", "limit": 5}
    response = client.post("/api/import/resolve", params=auth(), json=body)
    assert response.json()["subsonic-response"]["error"]["code"] == 10


# --- Яндекс Музыка --------------------------------------------------------


@pytest.mark.anyio
async def test_yandex_export_builds_lines(monkeypatch):
    async def fake_get(path, token):
        if path.startswith("/account/status"):
            return {"account": {"uid": 42}}
        if path.startswith("/users/42/likes/tracks"):
            return {
                "library": {
                    "tracks": [
                        {"track": {"title": "Романс", "artists": [{"name": "Сплин"}]}},
                        {"track": {"title": "Без артиста", "artists": []}},
                    ]
                }
            }
        if path == "/users/42/playlists/list":
            return [{"kind": 3, "title": "Любимое"}]
        if path == "/users/42/playlists/3":
            return {"tracks": [{"track": {"title": "Романс", "artists": [{"name": "Сплин"}]}}]}
        raise AssertionError(f"неожиданный путь {path}")

    monkeypatch.setattr(yandex, "_get", fake_get)
    lines = await yandex.export_lines("token", include_playlists=True)

    assert lines == ["Сплин - Романс"], "дубли убраны, трек без артиста пропущен"


@pytest.mark.anyio
async def test_yandex_rejects_bad_token(monkeypatch):
    async def fake_get(path, token):
        raise yandex.YandexError("Токен не подошёл или истёк")

    monkeypatch.setattr(yandex, "_get", fake_get)
    with pytest.raises(yandex.YandexError):
        await yandex.export_lines("bad")


@pytest.mark.anyio
async def test_yandex_export_stops_at_limit(monkeypatch):
    """Лимит обрезает лайки и не даёт ходить за плейлистами: один трек — один запрос."""

    async def fake_get(path, token):
        if path.startswith("/account/status"):
            return {"account": {"uid": 42}}
        if path.startswith("/users/42/likes/tracks"):
            return {
                "library": {
                    "tracks": [
                        {"track": {"title": f"Трек{i}", "artists": [{"name": "Артист"}]}}
                        for i in range(1, 6)
                    ]
                }
            }
        raise AssertionError(f"лишний запрос {path}")

    monkeypatch.setattr(yandex, "_get", fake_get)
    lines = await yandex.export_lines("token", include_playlists=True, limit=2)

    assert lines == ["Артист - Трек1", "Артист - Трек2"]


# --- импорт из Яндекса одним действием ------------------------------------


def _likes_get(tracks: list[dict]):
    """Подделка Яндекса: только лайки, плейлистов нет."""

    async def fake_get(path, token):
        if path.startswith("/account/status"):
            return {"account": {"uid": 7}}
        if path.startswith("/users/7/likes/tracks"):
            return {"library": {"tracks": [{"track": track} for track in tracks]}}
        if path == "/users/7/playlists/list":
            return []
        raise AssertionError(f"неожиданный путь {path}")

    return fake_get


def _echo_search(queries: list[str] | None = None):
    """Подделка каталога: отдаёт трек, собранный из слов запроса."""
    counter = {"n": 0}

    async def fake_search(db_path, query, limit=25):
        if queries is not None:
            queries.append(query)
        counter["n"] += 1
        words = query.split()
        return {
            "tracks": [
                {
                    "id": str(counter["n"]),
                    "title": words[-1],
                    "artist": " ".join(words[:-1]),
                    "explicit": False,
                }
            ]
        }

    return fake_search


def test_yandex_all_imports_in_one_call(client, monkeypatch):
    tracks = [
        {"title": "Романс", "artists": [{"name": "Сплин"}]},
        {"title": "Печаль", "artists": [{"name": "Кино"}]},
    ]
    monkeypatch.setattr(yandex, "_get", _likes_get(tracks))
    monkeypatch.setattr(catalog, "search", _echo_search())

    body = {"token": "token", "include_playlists": False}
    result = client.post("/api/import/yandex/all", params=auth(), json=body).json()

    assert result == {
        "status": "ok",
        "lines": 2,
        "resolved": 2,
        "added": 2,
        "queued": 2,
        "missed": 0,
    }
    likes = client.get("/api/likes", params=auth()).json()["tracks"]
    assert len(likes) == 2, "треки уже в библиотеке, ручной commit не нужен"


def test_yandex_all_counts_missed(client, monkeypatch):
    tracks = [
        {"title": "Романс", "artists": [{"name": "Сплин"}]},
        {"title": "Ничего", "artists": [{"name": "Некто"}]},
    ]

    async def fake_search(db_path, query, limit=25):
        if query.startswith("Некто"):
            return {"tracks": []}
        return {"tracks": [{"id": "1", "title": "Романс", "artist": "Сплин", "explicit": False}]}

    monkeypatch.setattr(yandex, "_get", _likes_get(tracks))
    monkeypatch.setattr(catalog, "search", fake_search)

    result = client.post(
        "/api/import/yandex/all", params=auth(), json={"token": "token"}
    ).json()

    assert result["lines"] == 2
    assert result["resolved"] == 1
    assert result["added"] == 1
    assert result["missed"] == 1


def test_yandex_all_caps_at_sixty_tracks(client, monkeypatch):
    tracks = [
        {"title": f"Трек{i}", "artists": [{"name": "Артист"}]} for i in range(1, 81)
    ]
    monkeypatch.setattr(yandex, "_get", _likes_get(tracks))
    monkeypatch.setattr(catalog, "search", _echo_search())

    result = client.post(
        "/api/import/yandex/all", params=auth(), json={"token": "token", "limit": 500}
    ).json()

    assert result["lines"] == 60, "больше 60 треков за вызов не берём"
    assert result["resolved"] == 60
    assert result["added"] == 60
    assert result["queued"] == 60


def test_yandex_all_honours_smaller_limit(client, monkeypatch):
    tracks = [
        {"title": f"Трек{i}", "artists": [{"name": "Артист"}]} for i in range(1, 11)
    ]
    monkeypatch.setattr(yandex, "_get", _likes_get(tracks))
    monkeypatch.setattr(catalog, "search", _echo_search())

    result = client.post(
        "/api/import/yandex/all", params=auth(), json={"token": "token", "limit": 3}
    ).json()

    assert result["lines"] == 3


def test_yandex_all_needs_token(client):
    response = client.post("/api/import/yandex/all", params=auth(), json={"token": "  "})
    assert response.json()["subsonic-response"]["error"]["code"] == 10


def test_yandex_all_reports_yandex_error(client, monkeypatch):
    async def fake_get(path, token):
        raise yandex.YandexError("Токен не подошёл или истёк")

    monkeypatch.setattr(yandex, "_get", fake_get)
    response = client.post(
        "/api/import/yandex/all", params=auth(), json={"token": "bad"}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert "Токен" in response.json()["error"]
