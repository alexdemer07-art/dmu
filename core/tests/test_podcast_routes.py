"""HTTP-ручки подкастов: авторизация, поиск, полки и ошибки Apple."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import podcasts
from app.config import Settings
from app.db import connect
from app.main import create_app
from app.routes import podcasts as podcast_routes

FIXTURES = Path(__file__).parent / "fixtures" / "podcasts"

OWNER = "tester"
PASSWORD = "secret-pass"
AUTH = {"u": OWNER, "p": PASSWORD, "v": "1.15.0", "c": "test", "f": "json"}


def make_client(tmp_path, secret_key):
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user=OWNER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    app = create_app(settings)
    return TestClient(app, base_url="https://testserver"), settings


def test_podcast_search_requires_auth_and_query(tmp_path, secret_key):
    client, _ = make_client(tmp_path, secret_key)
    unauth = client.get("/api/podcasts/search", params={"q": "история"})
    assert unauth.json()["subsonic-response"]["status"] == "failed"

    no_q = client.get("/api/podcasts/search", params={**AUTH, "q": "  "})
    assert no_q.json()["subsonic-response"]["error"]["code"] == 10


def test_podcast_routes_return_apple_results_and_cache(tmp_path, secret_key, monkeypatch):
    client, settings = make_client(tmp_path, secret_key)
    monkeypatch.setattr(podcasts, "APPLE_MIN_INTERVAL_SECONDS", 0)
    calls: list = []

    async def fake_fetch(url: str, params: dict | None = None) -> dict:
        calls.append(url)
        if "marketingtools" in url:
            return {
                "feed": {
                    "results": [
                        {
                            "id": "222",
                            "name": "Топ шоу",
                            "artistName": "Автор",
                            "artworkUrl100": "https://img.example.test/100.jpg",
                            "genres": [{"name": "История"}],
                        }
                    ]
                }
            }
        if (params or {}).get("term") == "тестовый подкаст":
            return {
                "results": [
                    {
                        "collectionId": 111,
                        "collectionName": "Подкаст про тест",
                        "artistName": "Автор",
                        "feedUrl": "https://example.test/rss.xml",
                        "artworkUrl600": "https://img.example.test/600.jpg",
                        "genres": ["История"],
                    }
                ]
            }
        return {"results": []}

    monkeypatch.setattr(podcasts, "_fetch_json", fake_fetch)

    found = client.get("/api/podcasts/search", params={**AUTH, "q": "тестовый подкаст"})
    body = found.json()
    assert body["status"] == "ok"
    assert body["query"] == "тестовый подкаст"
    assert body["shows"][0]["id"] == "pd_111"
    assert body["shows"][0]["title"] == "Подкаст про тест"

    home = client.get("/api/podcasts/home", params=AUTH)
    home_body = home.json()
    assert home_body["status"] == "ok"
    assert home_body["shelves"][0]["key"] == "top_ru"
    assert home_body["shelves"][0]["shows"][0]["id"] == "pd_222"

    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM podcast_shows").fetchone()[0] >= 2
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 0


def test_podcast_search_failure_returns_failed_without_leaking_url(tmp_path, secret_key, monkeypatch):
    client, _ = make_client(tmp_path, secret_key)
    monkeypatch.setattr(podcasts, "APPLE_MIN_INTERVAL_SECONDS", 0)

    async def boom(url: str, params: dict | None = None) -> dict:
        raise podcasts.PodcastError("Apple unavailable: HTTP 503")

    monkeypatch.setattr(podcasts, "_fetch_json", boom)
    response = client.get("/api/podcasts/search", params={**AUTH, "q": "не найдётся"})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "failed"
    assert "http://" not in body["error"].lower()
    assert "https://" not in body["error"].lower()


def _insert_show(settings: Settings, *, cover_url: str | None = "https://img.example.test/600.jpg") -> None:
    with connect(settings.db_path) as conn:
        podcasts.upsert_shows(
            conn,
            [
                {
                    "id": "pd_111",
                    "apple_id": "111",
                    "title": "Подкаст про тест",
                    "author": "Автор",
                    "cover_url": cover_url,
                    "genres": ["История"],
                    "feed_url": "https://example.test/rss.xml",
                }
            ],
        )


def test_podcast_show_route_returns_detail_and_hides_audio_url(tmp_path, secret_key, monkeypatch):
    client, settings = make_client(tmp_path, secret_key)
    _insert_show(settings)

    async def fake_fetch(url: str, etag: str | None, modified: str | None):
        return podcasts.FeedResult(
            status=200, body=(FIXTURES / "russian_feed.xml").read_bytes()
        )

    monkeypatch.setattr(podcasts, "_fetch_feed", fake_fetch)
    response = client.get("/api/podcasts/pd_111", params=AUTH)
    body = response.json()
    assert body["status"] == "ok"
    assert body["show"]["id"] == "pd_111"
    assert [ep["id"] for ep in body["episodes"]]
    for ep in body["episodes"]:
        assert "audio_url" not in ep

    missing = client.get("/api/podcasts/pd_missing", params=AUTH)
    assert missing.json()["subsonic-response"]["error"]["code"] == 70

    unauth = client.get("/api/podcasts/pd_111")
    assert unauth.json()["subsonic-response"]["status"] == "failed"


def test_podcast_show_route_rejects_non_russian_feed(tmp_path, secret_key, monkeypatch):
    client, settings = make_client(tmp_path, secret_key)
    _insert_show(settings)

    async def fake_fetch(url: str, etag: str | None, modified: str | None):
        return podcasts.FeedResult(
            status=200, body=(FIXTURES / "non_russian_feed.xml").read_bytes()
        )

    monkeypatch.setattr(podcasts, "_fetch_feed", fake_fetch)
    body = client.get("/api/podcasts/pd_111", params=AUTH).json()
    assert body["status"] == "failed"
    assert "русскоязыч" in body["error"]


def test_podcast_cover_route_uses_only_stored_url_and_cache(tmp_path, secret_key, monkeypatch):
    client, settings = make_client(tmp_path, secret_key)
    _insert_show(settings)

    async def allow(host: str) -> bool:
        return True

    monkeypatch.setattr(podcasts, "is_public_host", allow)
    calls: list = []

    async def fake_fetch(cache_dir, url: str, max_bytes: int):
        calls.append(url)
        path = Path(cache_dir) / "cover.img"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake-image")
        return path

    monkeypatch.setattr(podcast_routes.covers, "get_or_fetch", fake_fetch)
    ok = client.get("/api/podcasts/pd_111/cover", params=AUTH)
    assert ok.status_code == 200
    assert ok.content == b"fake-image"
    assert calls == ["https://img.example.test/600.jpg"]

    missing = client.get("/api/podcasts/pd_missing/cover", params=AUTH)
    assert missing.status_code == 404

    # Произвольный URL через query не принимается: только сохранённый.
    arbitrary = client.get(
        "/api/podcasts/pd_111/cover",
        params={**AUTH, "url": "https://evil.example.test/x.jpg"},
    )
    assert arbitrary.status_code == 200
    assert calls[-1] == "https://img.example.test/600.jpg"


def test_podcast_cover_route_rejects_insecure_stored_url(tmp_path, secret_key, monkeypatch):
    client, settings = make_client(tmp_path, secret_key)
    _insert_show(settings, cover_url="http://insecure.example.test/cover.jpg")
    body = client.get("/api/podcasts/pd_111/cover", params=AUTH)
    assert body.status_code == 404


def test_podcast_favorite_route_requires_csrf_for_cookie_and_supports_bearer(
    tmp_path, secret_key, monkeypatch
):
    client, settings = make_client(tmp_path, secret_key)
    _insert_show(settings)
    login = client.post(
        "/api/auth/login", json={"username": OWNER, "password": PASSWORD}
    )
    assert login.status_code == 200, login.text

    no_csrf = client.post(
        "/api/podcasts/pd_111/favorite", json={"favorite": True}
    )
    assert no_csrf.status_code == 403

    ok = client.post(
        "/api/podcasts/pd_111/favorite",
        json={"favorite": True},
        headers={"X-DMU-CSRF": "1"},
    )
    assert ok.status_code == 200
    assert ok.json() == {"status": "ok", "show_id": "pd_111", "favorite": True}

    again = client.post(
        "/api/podcasts/pd_111/favorite",
        json={"favorite": True},
        headers={"X-DMU-CSRF": "1"},
    )
    assert again.json()["favorite"] is True

    # Выход снимает cookie; query-авторизация (как Subsonic) не требует CSRF.
    logout = client.post("/api/auth/logout", headers={"X-DMU-CSRF": "1"})
    assert logout.status_code == 200
    off = client.post(
        "/api/podcasts/pd_111/favorite",
        params=AUTH,
        json={"favorite": False},
    )
    assert off.status_code == 200
    assert off.json()["favorite"] is False

    missing = client.post(
        "/api/podcasts/pd_missing/favorite",
        params=AUTH,
        json={"favorite": True},
    )
    assert missing.json()["subsonic-response"]["error"]["code"] == 70


def test_podcast_favorites_route_returns_new_episodes(tmp_path, secret_key, monkeypatch):
    client, settings = make_client(tmp_path, secret_key)
    _insert_show(settings)

    async def fake_fetch(url: str, etag: str | None, modified: str | None):
        return podcasts.FeedResult(
            status=200, body=(FIXTURES / "russian_feed.xml").read_bytes()
        )

    monkeypatch.setattr(podcasts, "_fetch_feed", fake_fetch)
    client.get("/api/podcasts/pd_111", params=AUTH)
    client.post("/api/podcasts/pd_111/favorite", params=AUTH, json={"favorite": True})

    body = client.get("/api/podcasts/favorites", params=AUTH).json()
    assert body["status"] == "ok"
    assert [show["id"] for show in body["shows"]] == ["pd_111"]
    assert len(body["new_episodes"]) == 2

    client.post("/api/podcasts/pd_111/favorite", params=AUTH, json={"favorite": False})
    empty = client.get("/api/podcasts/favorites", params=AUTH).json()
    assert empty["shows"] == []
    assert empty["new_episodes"] == []


def test_podcast_progress_and_continue_routes(tmp_path, secret_key, monkeypatch):
    client, settings = make_client(tmp_path, secret_key)
    _insert_show(settings)

    async def fake_fetch(url: str, etag: str | None, modified: str | None):
        return podcasts.FeedResult(
            status=200, body=(FIXTURES / "russian_feed.xml").read_bytes()
        )

    monkeypatch.setattr(podcasts, "_fetch_feed", fake_fetch)
    detail = client.get("/api/podcasts/pd_111", params=AUTH).json()
    episode = detail["episodes"][0]

    unauth = client.post(
        "/api/podcasts/progress",
        json={"episode_id": episode["id"], "position_ms": 1000, "duration_ms": 10000},
    )
    assert unauth.json()["subsonic-response"]["status"] == "failed"

    missing = client.post(
        "/api/podcasts/progress",
        params=AUTH,
        json={"episode_id": "pe_missing", "position_ms": 1000, "duration_ms": 10000},
    )
    assert missing.json()["subsonic-response"]["error"]["code"] == 70

    no_episode = client.post("/api/podcasts/progress", params=AUTH, json={})
    assert no_episode.json()["subsonic-response"]["error"]["code"] == 10

    saved = client.post(
        "/api/podcasts/progress",
        params=AUTH,
        json={"episode_id": episode["id"], "position_ms": 50000, "duration_ms": 100000},
    ).json()
    assert saved["status"] == "ok"
    assert saved["played"] is False
    assert saved["in_progress"] is True

    cont = client.get("/api/podcasts/continue", params=AUTH).json()
    assert cont["status"] == "ok"
    assert [ep["id"] for ep in cont["episodes"]] == [episode["id"]]
    assert cont["episodes"][0]["show_title"] == "История за час"

    played = client.post(
        "/api/podcasts/progress",
        params=AUTH,
        json={"episode_id": episode["id"], "position_ms": 95000, "duration_ms": 100000},
    ).json()
    assert played["played"] is True
    assert client.get("/api/podcasts/continue", params=AUTH).json()["episodes"] == []

    # Подкасты не попали в музыкальные лайки/историю/статистику.
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM listens").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM stats_daily").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 0


def test_podcast_show_pagination_and_dismiss_progress_routes(
    tmp_path, secret_key, monkeypatch
):
    client, settings = make_client(tmp_path, secret_key)
    _insert_show(settings)

    async def fake_fetch(url: str, etag: str | None, modified: str | None):
        return podcasts.FeedResult(
            status=200, body=(FIXTURES / "russian_feed.xml").read_bytes()
        )

    monkeypatch.setattr(podcasts, "_fetch_feed", fake_fetch)
    page = client.get(
        "/api/podcasts/pd_111", params={**AUTH, "limit": "1", "offset": "0"}
    ).json()
    assert page["status"] == "ok"
    assert page["episodes_total"] == 2
    assert page["has_more"] is True
    assert [ep["title"] for ep in page["episodes"]] == ["Выпуск 3 — Москва"]
    assert page["episodes"][0]["episode_number"] == 3

    episode = page["episodes"][0]
    client.post(
        "/api/podcasts/progress",
        params=AUTH,
        json={"episode_id": episode["id"], "position_ms": 50000, "duration_ms": 100000},
    )
    assert len(client.get("/api/podcasts/continue", params=AUTH).json()["episodes"]) == 1

    unauth = client.delete(f"/api/podcasts/progress/{episode['id']}")
    assert unauth.json()["subsonic-response"]["status"] == "failed"

    # Cookie-сессия без CSRF не может удалить прогресс.
    login = client.post(
        "/api/auth/login", json={"username": OWNER, "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    no_csrf = client.delete(f"/api/podcasts/progress/{episode['id']}")
    assert no_csrf.status_code == 403
    ok = client.delete(
        f"/api/podcasts/progress/{episode['id']}",
        headers={"X-DMU-CSRF": "1"},
    )
    assert ok.status_code == 200
    assert ok.json() == {"status": "ok", "episode_id": episode["id"], "removed": True}
    assert client.get("/api/podcasts/continue", params=AUTH).json()["episodes"] == []

    client.post("/api/auth/logout", headers={"X-DMU-CSRF": "1"})
    again = client.delete(f"/api/podcasts/progress/{episode['id']}", params=AUTH)
    assert again.json()["removed"] is False
    missing = client.delete("/api/podcasts/progress/pe_missing", params=AUTH)
    assert missing.json()["subsonic-response"]["error"]["code"] == 70


class _FakeUpstream:
    def __init__(self, chunks=(), *, status_code=200, headers=None):
        self.status_code = status_code
        self.headers = headers or {"content-type": "audio/mpeg",
                                   "content-range": "bytes 0-4/10",
                                   "accept-ranges": "bytes",
                                   "etag": '"ep"'}
        self._chunks = list(chunks)
        self.closed = False

    async def aiter_raw(self):
        for chunk in self._chunks:
            yield chunk

    async def aclose(self):
        self.closed = True


def _seed_episode(settings: Settings, *, audio_url: str = "https://cdn.example.test/ep3.mp3") -> str:
    with connect(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO podcast_shows(id, title, feed_url) "
            "VALUES('pd_s', 'Шоу', 'https://example.test/s.xml')"
        )
        conn.execute(
            "INSERT INTO podcast_episodes(id, show_id, title, audio_url) "
            "VALUES('pe_1', 'pd_s', 'Выпуск', ?)",
            (audio_url,),
        )
    return "pe_1"


def test_podcast_stream_defaults_to_302_and_proxies_with_range(tmp_path, secret_key, monkeypatch):
    client, settings = make_client(tmp_path, secret_key)
    episode_id = _seed_episode(settings)

    async def allow(host: str) -> bool:
        return True

    monkeypatch.setattr(podcasts, "is_public_host", allow)

    unauth = client.get(
        f"/api/podcasts/episodes/{episode_id}/stream",
        params={"fallback": "1"},
        follow_redirects=False,
    )
    assert "subsonic-response" in unauth.json()

    direct = client.get(
        f"/api/podcasts/episodes/{episode_id}/stream",
        params={**AUTH, "fallback": "1"},
        follow_redirects=False,
    )
    assert direct.status_code == 302
    assert direct.headers["location"] == "https://cdn.example.test/ep3.mp3"

    seen: list = []

    async def fake_open(db_path, ep_id, range_header=None):
        seen.append((ep_id, range_header))
        return _FakeUpstream([b"audi", b"o"], status_code=206)

    monkeypatch.setattr(podcasts, "open_episode_audio", fake_open)
    proxied = client.get(
        f"/api/podcasts/episodes/{episode_id}/stream",
        params={**AUTH, "fallback": "1", "proxy": "1"},
        headers={"Range": "bytes=0-4"},
    )
    assert proxied.status_code == 206
    assert proxied.content == b"audio"
    assert proxied.headers["content-range"] == "bytes 0-4/10"
    assert proxied.headers["accept-ranges"] == "bytes"
    assert proxied.headers["etag"] == '"ep"'
    assert seen == [(episode_id, "bytes=0-4")]

    # Аудиофайлы на диск не легли.
    audio_files = [
        p for p in settings.db_path.parent.rglob("*")
        if p.is_file() and p.suffix.lower() in {".mp3", ".m4a", ".aac", ".ogg", ".wav"}
    ]
    assert audio_files == []


def test_podcast_stream_rejects_insecure_url_and_upstream_errors(tmp_path, secret_key, monkeypatch):
    client, settings = make_client(tmp_path, secret_key)
    episode_id = _seed_episode(settings, audio_url="http://cdn.example.test/ep3.mp3")
    body = client.get(
        f"/api/podcasts/episodes/{episode_id}/stream",
        params={**AUTH, "fallback": "1"},
        follow_redirects=False,
    ).json()
    assert body["subsonic-response"]["error"]["code"] == 70

    missing = client.get(
        "/api/podcasts/episodes/pe_missing/stream",
        params={**AUTH, "fallback": "1"},
        follow_redirects=False,
    ).json()
    assert missing["subsonic-response"]["error"]["code"] == 70

    # Внутренний хост отклоняется и с proxy=1.
    with connect(settings.db_path) as conn:
        conn.execute(
            "UPDATE podcast_episodes SET audio_url = ? WHERE id = ?",
            ("https://127.0.0.1/ep3.mp3", episode_id),
        )
    proxied = client.get(
        f"/api/podcasts/episodes/{episode_id}/stream",
        params={**AUTH, "proxy": "1"},
    ).json()
    assert proxied["subsonic-response"]["error"]["code"] == 70

    async def boom(db_path, ep_id, range_header=None):
        raise podcasts.PodcastError("источник ответил HTTP 403")

    monkeypatch.setattr(podcasts, "is_public_host", lambda host: _async_true())
    monkeypatch.setattr(podcasts, "open_episode_audio", boom)
    upstream_error = client.get(
        f"/api/podcasts/episodes/{episode_id}/stream",
        params={**AUTH, "proxy": "1"},
    ).json()
    assert upstream_error["subsonic-response"]["error"]["code"] == 70


async def _async_true() -> bool:
    return True


@pytest.mark.anyio
async def test_open_episode_audio_validates_redirects_and_handles_errors(tmp_path, monkeypatch):
    from app.db import init_db

    db = tmp_path / "dmu.db"
    init_db(db)
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO podcast_shows(id, title, feed_url) "
            "VALUES('pd_s', 'Шоу', 'https://example.test/s.xml')"
        )
        conn.execute(
            "INSERT INTO podcast_episodes(id, show_id, title, audio_url) "
            "VALUES('pe_1', 'pd_s', 'Выпуск', 'https://cdn.example.test/ep3.mp3')"
        )

    public_hosts = {"cdn.example.test"}

    async def allow(host: str) -> bool:
        return host in public_hosts

    monkeypatch.setattr(podcasts, "is_public_host", allow)

    class FakeClient:
        def __init__(self, responses):
            self.responses = list(responses)
            self.requests = []

        def build_request(self, method, url, headers=None):
            self.requests.append((method, url, headers))
            return {"method": method, "url": url, "headers": headers}

        async def send(self, request, stream=True):
            return self.responses.pop(0)

        async def aclose(self):
            return None

    from app import podcasts as podcasts_module

    redirect = _FakeUpstream(status_code=302, headers={"location": "http://127.0.0.1/x.mp3"})
    fake = FakeClient([redirect])
    monkeypatch.setattr(podcasts_module, "_stream_client", lambda: fake)
    with pytest.raises(podcasts_module.PodcastError, match="https"):
        await podcasts_module.open_episode_audio(db, "pe_1", "bytes=0-0")
    assert redirect.closed is True

    forbidden = _FakeUpstream(status_code=403)
    fake2 = FakeClient([forbidden])
    monkeypatch.setattr(podcasts_module, "_stream_client", lambda: fake2)
    with pytest.raises(podcasts_module.PodcastError, match="HTTP 403"):
        await podcasts_module.open_episode_audio(db, "pe_1")
    assert forbidden.closed is True

    ok_response = _FakeUpstream([b"ok"], status_code=206)
    fake3 = FakeClient([ok_response])
    monkeypatch.setattr(podcasts_module, "_stream_client", lambda: fake3)
    response = await podcasts_module.open_episode_audio(db, "pe_1", "bytes=0-1")
    assert response is ok_response
    assert fake3.requests[0][2]["range"] == "bytes=0-1"
