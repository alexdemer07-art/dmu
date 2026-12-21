"""Полный трек: `/api/play` заводит карточку, `/api/stream` отдаёт звук.

Порядок, который проверяется здесь: узел-держатель файла (ПК) → серверный
источник → код 70. Аудио везде транзитное: на диск не оседает ни байта.

Сеть в тестах не трогается: `media._open_upstream` (ПК) и `player._open_source`
(интернет) подменяются, `sources.resolve` — тоже.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import sources
from app.config import Settings
from app.db import connect
from app.main import create_app
from app.routes import media, player
from app.subsonic import SubsonicError

USER = "tester"
PASSWORD = "secret-pass"

CARD = {
    "id": "3135553",
    "title": "Романс",
    "artist": "Сплин",
    "album": "Гранатовый альбом",
    "duration": 205,
    "preview": "https://cdnt-preview.dzcdn.net/api/1/1/x.mp3",
    "source": "deezer",
}

SOURCE_URL = "https://ru.hitmoz.org/get/music/20250812/splin_-_romans.mp3"


@pytest.fixture()
def settings(tmp_path, secret_key) -> Settings:
    return Settings(
        db_path=tmp_path / "data" / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
        tunnel_url="http://127.0.0.1:8090",
    )


@pytest.fixture()
def client(settings, secret_key) -> TestClient:
    app = create_app(settings)
    seed_track(settings.db_path)
    return TestClient(app, base_url="https://testserver")


def seed_track(db_path: Path) -> None:
    """Один трек в каталоге: без него `/api/stream` ответит 70 до всякой сети."""
    with connect(db_path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute(
            "INSERT INTO albums(id, artist_id, name) VALUES('al_1', 'ar_1', 'Гранатовый')"
        )
        conn.execute(
            "INSERT INTO tracks(id, album_id, artist_id, title, duration) "
            "VALUES('tr_1', 'al_1', 'ar_1', 'Романс', 205)"
        )


def auth() -> dict:
    return {"u": USER, "p": PASSWORD, "v": "1.15.0", "c": "test", "f": "json"}


def login(client: TestClient) -> None:
    """Вход в веб: дальше браузер ходит по cookie, а не по `u`/`p`."""
    response = client.post("/api/auth/login", json={"username": USER, "password": PASSWORD})
    assert response.status_code == 200, response.text


# --- 11. карточка трека без лайка и задания -----------------------------------


def test_play_does_not_like_or_queue(client, settings):
    """«Играть» — не «лайкнуть»: карточка в каталоге есть, лайка и задания нет."""
    body = client.post("/api/play", params=auth(), json=CARD).json()

    assert body["stream"] == "/api/stream/tr_3135553"

    with connect(settings.db_path) as conn:
        track = conn.execute(
            "SELECT id, title, duration FROM tracks WHERE id = 'tr_3135553'"
        ).fetchone()
        likes = conn.execute("SELECT COUNT(*) AS n FROM likes").fetchone()["n"]
        jobs = conn.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"]

    assert track is not None, "карточка должна попасть в каталог"
    assert (track["title"], track["duration"]) == ("Романс", 205)
    assert likes == 0, "прослушивание не ставит лайк"
    assert jobs == 0, "прослушивание не создаёт задание на скачивание"


# --- 12. вход: без сессии — код 10, с cookie — играет -------------------------


class FakeUpstream:
    """Ответ источника: те же поля, что у httpx.Response, но без сети."""

    def __init__(self, status_code: int = 200, *, chunks=(b"ID3",), headers=None) -> None:
        self.status_code = status_code
        self.headers = headers or {"content-type": "audio/mpeg"}
        self._chunks = chunks

    async def aiter_raw(self):
        for chunk in self._chunks:
            yield chunk

    async def aclose(self) -> None:
        return None


class FakeClient:
    async def aclose(self) -> None:
        return None


@pytest.fixture()
def source(monkeypatch):
    """Подменяет серверный источник: `resolve` и открытие потока.

    Возвращает список запросов, чтобы тесты видели, куда и с какими заголовками
    сервер пошёл.
    """
    calls: dict[str, list] = {"resolved": [], "opened": []}

    async def fake_resolve(_settings, track: str) -> sources.Stream:
        calls["resolved"].append(track)
        return sources.Stream(
            track_id=track, provider="hitmo", url=SOURCE_URL, mime="audio/mpeg"
        )

    async def fake_open(url: str, headers: dict[str, str]):
        calls["opened"].append((url, dict(headers)))
        return FakeUpstream()

    monkeypatch.setattr(player, "_resolve_source", fake_resolve)
    monkeypatch.setattr(player, "_open_source", fake_open)
    return calls


def test_stream_requires_auth(client, source):
    """Без cookie и без `u`/`p` — код 10: аудио не анонимно."""
    body = client.get("/api/stream/tr_1").json()
    assert body["subsonic-response"]["error"]["code"] == 10
    assert source["opened"] == []


def test_stream_plays_with_cookie(client, source):
    """Браузер ходит по cookie: `<audio src>` не умеет нести `u`/`p`."""
    login(client)
    response = client.get("/api/stream/tr_1")

    assert response.status_code == 200
    assert response.content == b"ID3"
    assert response.headers["content-type"] == "audio/mpeg"
    assert source["opened"] == [(SOURCE_URL, {})]


# --- 13. держатель файла выигрывает у серверного поиска -----------------------


def _give_peer_a_file(settings, blob_hash: str = "a" * 64) -> None:
    """Узел владельца держит файл трека и имеет свой туннель."""
    with connect(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO blobs(hash, size, suffix) VALUES(?, 100, 'mp3')", (blob_hash,)
        )
        conn.execute(
            "INSERT INTO track_blobs(track_id, hash, is_verified) VALUES('tr_1', ?, 1)",
            (blob_hash,),
        )
        conn.execute(
            "INSERT INTO peers(id, user_id, name, tunnel_url, last_seen) "
            "VALUES('pr_1', 'u_owner', 'pc', 'http://127.0.0.1:8181', datetime('now'))"
        )
        conn.execute(
            "INSERT INTO peer_blobs(peer_id, hash) VALUES('pr_1', ?)", (blob_hash,)
        )


def test_peer_wins_over_server_source(client, settings, source, monkeypatch):
    """Есть файл на ПК — сервер не ищет источник вообще."""
    _give_peer_a_file(settings)
    tunnels: list[tuple[str, str]] = []

    async def fake_open(tunnel_url: str, url_path: str, headers: dict[str, str]):
        tunnels.append((tunnel_url, url_path))
        return FakeClient(), FakeUpstream(chunks=(b"PEER",))

    monkeypatch.setattr(media, "_open_upstream", fake_open)

    response = client.get("/api/stream/tr_1", params=auth())

    assert response.content == b"PEER"
    assert tunnels == [("http://127.0.0.1:8181", "/stream/tr_1")]
    assert source["resolved"] == [], "серверный поиск не должен запускаться"
    assert source["opened"] == []


# --- 14. ПК не держит файл — сервер достаёт ссылку сам ------------------------


def test_server_source_is_proxied(client, source):
    """Ни одного blob — сервер идёт в источник и отдаёт байты транзитом."""
    response = client.get("/api/stream/tr_1", params=auth())

    assert response.status_code == 200
    assert response.content == b"ID3"
    assert source["resolved"] == ["tr_1"]
    assert source["opened"] == [(SOURCE_URL, {})]


# --- 15. Range пробрасывается --------------------------------------------------


def test_range_is_forwarded(client, monkeypatch):
    """Перемотка работает: `Range` уходит в источник, ответ источника — клиенту."""
    opened: list[tuple[str, dict[str, str]]] = []

    async def fake_resolve(_settings, track: str) -> sources.Stream:
        return sources.Stream(track_id=track, provider="hitmo", url=SOURCE_URL, mime="audio/mpeg")

    async def fake_open(url: str, headers: dict[str, str]):
        opened.append((url, dict(headers)))
        return FakeUpstream(
            206,
            chunks=(b"ID",),
            headers={"content-type": "audio/mpeg", "content-range": "bytes 0-1/100"},
        )

    monkeypatch.setattr(player, "_resolve_source", fake_resolve)
    monkeypatch.setattr(player, "_open_source", fake_open)

    response = client.get("/api/stream/tr_1", params=auth(), headers={"range": "bytes=0-1"})

    assert response.status_code == 206
    assert response.content == b"ID"
    assert response.headers["content-range"] == "bytes 0-1/100"
    assert opened == [(SOURCE_URL, {"range": "bytes=0-1"})]


# --- 16. протухшая ссылка: забыть и разрешить один раз ------------------------


def test_expired_url_is_resolved_once(client, settings, monkeypatch):
    """Источник ответил 403 — ссылку забываем и разрешаем заново ровно один раз."""
    old = "https://ru.hitmoz.org/get/music/20250812/old.mp3"
    new = "https://cdn12.deliciousoranges.com/get/music/20250812/new.mp3"
    resolved: list[str] = []
    opened: list[str] = []

    async def fake_resolve(_settings, track: str) -> sources.Stream:
        resolved.append(track)
        url = old if len(resolved) == 1 else new
        return sources.Stream(track_id=track, provider="hitmo", url=url, mime="audio/mpeg")

    async def fake_open(url: str, headers: dict[str, str]):
        opened.append(url)
        status = 403 if url == old else 200
        return FakeUpstream(status, chunks=(b"OK",))

    monkeypatch.setattr(player, "_resolve_source", fake_resolve)
    monkeypatch.setattr(player, "_open_source", fake_open)

    with connect(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO source_streams(track_id, provider, url, expires_at) "
            "VALUES('tr_1', 'hitmo', ?, '2999-01-01 00:00:00')",
            (old,),
        )

    response = client.get("/api/stream/tr_1", params=auth())

    assert response.status_code == 200
    assert response.content == b"OK"
    assert resolved == ["tr_1", "tr_1"], "ровно одно переразрешение"
    assert opened == [old, new], "вторая попытка — по новой ссылке"

    with connect(settings.db_path) as conn:
        left = conn.execute("SELECT COUNT(*) AS n FROM source_streams").fetchone()["n"]
    assert left == 0, "протухшая ссылка не должна остаться в кэше"


# --- 17. чужой адрес источника не проксируется --------------------------------


def test_foreign_url_is_not_proxied(client, monkeypatch):
    """Ссылка вне allowlist — отказ до любого сетевого запроса."""
    opened: list[str] = []

    async def fake_resolve(_settings, track: str) -> sources.Stream:
        return sources.Stream(track_id=track, provider="hitmo", url="https://evil.example/x.mp3")

    async def fake_open(url: str, headers: dict[str, str]):
        opened.append(url)
        return FakeUpstream()

    monkeypatch.setattr(player, "_resolve_source", fake_resolve)
    monkeypatch.setattr(player, "_open_source", fake_open)

    body = client.get("/api/stream/tr_1", params=auth()).json()

    assert body["subsonic-response"]["error"]["code"] == 70
    assert opened == [], "запрос к чужому хосту не должен уйти вообще"


def test_redirect_to_foreign_host_is_not_followed(client, monkeypatch):
    """Первый хост свой, редирект — на чужой: дальше не идём."""
    opened: list[str] = []

    async def fake_resolve(_settings, track: str) -> sources.Stream:
        return sources.Stream(track_id=track, provider="hitmo", url=SOURCE_URL, mime="audio/mpeg")

    async def fake_open(url: str, headers: dict[str, str]):
        opened.append(url)
        return FakeUpstream(
            302, headers={"location": "https://evil.example/x.mp3"}
        )

    monkeypatch.setattr(player, "_resolve_source", fake_resolve)
    monkeypatch.setattr(player, "_open_source", fake_open)

    body = client.get("/api/stream/tr_1", params=auth()).json()

    assert body["subsonic-response"]["error"]["code"] == 70
    assert opened == [SOURCE_URL]


def test_redirect_to_cdn_is_followed(client, monkeypatch):
    """HitMo уводит mp3 на CDN: это тот же файл, и он разрешён."""
    cdn = "https://cdn12.deliciousoranges.com/get/music/20250812/x.mp3"
    opened: list[str] = []

    async def fake_resolve(_settings, track: str) -> sources.Stream:
        return sources.Stream(track_id=track, provider="hitmo", url=SOURCE_URL, mime="audio/mpeg")

    async def fake_open(url: str, headers: dict[str, str]):
        opened.append(url)
        if url == SOURCE_URL:
            return FakeUpstream(302, headers={"location": cdn})
        return FakeUpstream(chunks=(b"CDN",))

    monkeypatch.setattr(player, "_resolve_source", fake_resolve)
    monkeypatch.setattr(player, "_open_source", fake_open)

    response = client.get("/api/stream/tr_1", params=auth())

    assert response.content == b"CDN"
    assert opened == [SOURCE_URL, cdn]


# --- повтор: общий клиент и кэш конечного адреса CDN -------------------------


@pytest.fixture(autouse=True)
def _clean_player_cache(monkeypatch):
    """Общий клиент и кэш адресов живут в модуле: тесты не должны их наследовать."""
    monkeypatch.setattr(player, "_FINAL", {}, raising=False)
    monkeypatch.setattr(player, "_CLIENT", None, raising=False)
    monkeypatch.setattr(player, "_CLIENT_LOOP", None, raising=False)


def _fake_resolve(stream_url: str = SOURCE_URL):
    async def resolve(_settings, track: str) -> sources.Stream:
        return sources.Stream(
            track_id=track, provider="hitmo", url=stream_url, mime="audio/mpeg"
        )

    return resolve


def test_shared_client_is_reused_between_requests(monkeypatch):
    """Повтор не поднимает новый клиент: TLS-рукопожатие платится один раз."""
    created: list = []

    class Client:
        def __init__(self, **kwargs) -> None:
            self.closed = False
            created.append(self)

        @property
        def is_closed(self) -> bool:
            return self.closed

        def build_request(self, *args, **kwargs):
            return object()

        async def send(self, request, stream=True):
            return FakeUpstream()

        async def aclose(self) -> None:
            self.closed = True

    monkeypatch.setattr(player.httpx, "AsyncClient", Client)

    async def scenario() -> None:
        first = await player._open_source(SOURCE_URL, {})
        second = await player._open_source(SOURCE_URL, {})
        await first.aclose()
        await second.aclose()

    asyncio.run(scenario())

    assert len(created) == 1, "клиент должен переиспользоваться"
    assert created[0].closed is False, "между запросами общий клиент не закрываем"


def test_aclose_client_closes_the_shared_one(monkeypatch):
    """Остановка сервиса закрывает пул: иначе uvicorn ругается на живые сокеты."""
    closed: list[bool] = []

    class Client:
        def __init__(self, **kwargs) -> None:
            pass

        @property
        def is_closed(self) -> bool:
            return False

        def build_request(self, *args, **kwargs):
            return object()

        async def send(self, request, stream=True):
            return FakeUpstream()

        async def aclose(self) -> None:
            closed.append(True)

    monkeypatch.setattr(player.httpx, "AsyncClient", Client)

    async def scenario() -> None:
        await player._open_source(SOURCE_URL, {})
        await player.aclose_client()

    asyncio.run(scenario())

    assert closed == [True]


def test_final_url_cache_skips_redirect(client, monkeypatch):
    """Второй клик идёт прямо на CDN: цепочка редиректов уже известна."""
    cdn = "https://cdn12.deliciousoranges.com/get/music/20250812/x.mp3"
    opened: list[str] = []

    async def fake_open(url: str, headers: dict[str, str]):
        opened.append(url)
        if url == SOURCE_URL:
            return FakeUpstream(302, headers={"location": cdn})
        return FakeUpstream(chunks=(b"CDN",))

    monkeypatch.setattr(player, "_resolve_source", _fake_resolve())
    monkeypatch.setattr(player, "_open_source", fake_open)

    assert client.get("/api/stream/tr_1", params=auth()).content == b"CDN"
    assert client.get("/api/stream/tr_1", params=auth()).content == b"CDN"

    assert opened == [SOURCE_URL, cdn, cdn], "повтор не должен заново идти через зеркало"


def test_stale_final_url_is_refreshed(client, monkeypatch):
    """Кэш адреса не вечный: CDN ответил 403 — идём полной цепочкой и запоминаем заново."""
    cdn = "https://cdn12.deliciousoranges.com/get/music/20250812/x.mp3"
    opened: list[str] = []
    visits = {"cdn": 0}

    async def fake_open(url: str, headers: dict[str, str]):
        opened.append(url)
        if url == SOURCE_URL:
            return FakeUpstream(302, headers={"location": cdn})
        visits["cdn"] += 1
        if visits["cdn"] == 2:
            return FakeUpstream(403, chunks=())
        return FakeUpstream(chunks=(b"CDN",))

    monkeypatch.setattr(player, "_resolve_source", _fake_resolve())
    monkeypatch.setattr(player, "_open_source", fake_open)

    assert client.get("/api/stream/tr_1", params=auth()).content == b"CDN"
    assert client.get("/api/stream/tr_1", params=auth()).content == b"CDN"

    assert opened == [SOURCE_URL, cdn, cdn, SOURCE_URL, cdn]
    assert player.cached_final(SOURCE_URL) == cdn, "после обновления адрес снова запомнен"


def test_cached_final_outside_allowlist_is_ignored(client, monkeypatch):
    """Чужой адрес в кэше — это не повод стать открытым прокси."""
    opened: list[str] = []

    async def fake_open(url: str, headers: dict[str, str]):
        opened.append(url)
        return FakeUpstream(chunks=(b"ID3",))

    player.remember_final(SOURCE_URL, "https://evil.example/x.mp3")
    monkeypatch.setattr(player, "_resolve_source", _fake_resolve())
    monkeypatch.setattr(player, "_open_source", fake_open)

    assert client.get("/api/stream/tr_1", params=auth()).content == b"ID3"
    assert opened == [SOURCE_URL], "кэш с чужим хостом должен быть проигнорирован"


def test_final_url_cache_expires():
    """Протухший адрес не отдаём: CDN меняет ссылки, а 403 клиенту не нужен."""
    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    player.remember_final(SOURCE_URL, "https://cdn12.deliciousoranges.com/x.mp3", now=now)

    fresh = player.cached_final(SOURCE_URL, now=now + dt.timedelta(minutes=1))
    assert fresh == "https://cdn12.deliciousoranges.com/x.mp3"

    stale = player.cached_final(SOURCE_URL, now=now + dt.timedelta(seconds=player.FINAL_URL_TTL + 1))
    assert stale is None
    assert player.cached_final("https://ru.hitmoz.org/other.mp3", now=now) is None


def test_remember_final_ignores_useless_pairs():
    """Запоминать нечего, если адрес не изменился: лишняя память и лишний риск."""
    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    player.remember_final(SOURCE_URL, SOURCE_URL, now=now)
    assert player.cached_final(SOURCE_URL, now=now) is None

    player.remember_final("", "https://cdn12.deliciousoranges.com/x.mp3", now=now)
    assert player.cached_final("", now=now) is None


def test_final_url_cache_has_a_ceiling():
    """Подсказка не должна расти бесконечно: за долгую сессию это утечка.

    Кэш — не данные, а ускорение: вытеснить старый адрес дешевле, чем держать
    в памяти адреса всех треков, сыгранных за сутки.
    """
    now = dt.datetime(2026, 11, 21, 12, 0, 0)

    def origin(index: int) -> str:
        return f"https://ru.hitmoz.org/get/2025/{index}.mp3"

    def final(index: int) -> str:
        return f"https://cdn12.deliciousoranges.com/get/2025/{index}.mp3"

    for index in range(player.MAX_FINAL_URLS + 50):
        player.remember_final(origin(index), final(index), now=now)

    assert len(player._FINAL) <= player.MAX_FINAL_URLS
    assert player.cached_final(origin(0), now=now) is None, "самый старый вытеснен"
    newest = origin(player.MAX_FINAL_URLS + 49)
    assert player.cached_final(newest, now=now) == final(player.MAX_FINAL_URLS + 49)


def test_final_url_cache_drops_expired_entries_first():
    """Сначала выбрасываем протухшее: свежие подсказки полезнее."""
    old = dt.datetime(2026, 11, 21, 12, 0, 0)
    fresh = old + dt.timedelta(seconds=player.FINAL_URL_TTL + 1)

    for index in range(player.MAX_FINAL_URLS):
        player.remember_final(
            f"https://ru.hitmoz.org/get/2025/old-{index}.mp3",
            f"https://cdn12.deliciousoranges.com/get/2025/old-{index}.mp3",
            now=old,
        )

    player.remember_final(
        "https://ru.hitmoz.org/get/2025/new.mp3",
        "https://cdn12.deliciousoranges.com/get/2025/new.mp3",
        now=fresh,
    )

    assert len(player._FINAL) == 1, "протухшие ушли, новый остался"
    assert player.cached_final("https://ru.hitmoz.org/get/2025/new.mp3", now=fresh)


# --- 18. источника нет — код 70 -----------------------------------------------


def test_no_source_is_70(client, monkeypatch):
    """`SourceError` из добытчика — это Subsonic-код 70, а не 500."""
    def missing(*args, **kwargs):
        raise sources.SourceError("не нашлось")

    monkeypatch.setattr(player.sources, "resolve", missing)

    body = client.get("/api/stream/tr_1", params=auth()).json()
    assert body["subsonic-response"]["error"]["code"] == 70


def test_unknown_track_is_70(client, monkeypatch):
    monkeypatch.setattr(player.sources, "resolve", lambda *a, **k: pytest.fail("нечего искать"))

    body = client.get("/api/stream/tr_nope", params=auth()).json()
    assert body["subsonic-response"]["error"]["code"] == 70


# --- 20. на диске нет аудио ---------------------------------------------------


def test_stream_writes_no_audio(client, settings, source):
    """После проксирования в каталоге данных нет ни одного аудиофайла."""
    client.get("/api/stream/tr_1", params=auth())

    audio_suffixes = {".mp3", ".m4a", ".mp4", ".webm", ".opus", ".ogg", ".flac"}
    leftovers = [
        path
        for path in settings.db_path.parent.rglob("*")
        if path.is_file() and path.suffix.lower() in audio_suffixes
    ]
    assert leftovers == []


# --- зеркала HitMo из настроек ------------------------------------------------


def test_configured_mirror_is_used(tmp_path, secret_key, monkeypatch):
    """`DMU_HITMO_MIRRORS` доходит и до поиска, и до allowlist редиректов.

    Иначе настройка мёртвая: зеркало из `.env` не спрашивается, а его адрес
    отклоняется как «чужой хост» — ровно то, что было с `DMU_HITMO_CDN`.
    """
    settings = Settings(
        db_path=tmp_path / "data" / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
        hitmo_mirrors=("https://mirror.test",),
    )
    client = TestClient(create_app(settings), base_url="https://testserver")
    seed_track(settings.db_path)
    mirror_url = "https://mirror.test/get/music/2025/splin.mp3"
    seen: dict[str, list | tuple] = {}

    def fake_hitmo(artist, title, duration, *, mirrors):
        seen["mirrors"] = tuple(mirrors)
        return sources.Candidate(
            provider=sources.PROVIDER_HITMO, url=mirror_url, mime="audio/mpeg"
        )

    async def fake_open(url: str, headers: dict[str, str]):
        seen.setdefault("opened", []).append(url)
        return FakeUpstream(chunks=(b"MIRROR",))

    monkeypatch.setattr(sources, "_resolve_hitmo", fake_hitmo)
    monkeypatch.setattr(sources, "_resolve_youtube", lambda *a, **k: None)
    monkeypatch.setattr(player, "_open_source", fake_open)
    sources._FAILURES.clear()

    response = client.get("/api/stream/tr_1", params=auth())

    assert response.content == b"MIRROR"
    assert seen["mirrors"] == ("https://mirror.test",), "поиск должен идти по настройкам"
    assert seen["opened"] == [mirror_url], "зеркало из настроек должно быть в allowlist"

    # Второй клик читает кэш тем же списком зеркал: строка с этим хостом не
    # должна выглядеть чужой и вызывать новый поиск.
    seen.pop("mirrors", None)
    again = client.get("/api/stream/tr_1", params=auth())
    assert again.content == b"MIRROR"
    assert "mirrors" not in seen, "живая ссылка должна отдаваться из кэша"


# --- лог не пухнет: промах ПК — это debug -------------------------------------


def test_peer_miss_is_logged_at_debug(client, source, caplog):
    """Каждый трек без ПК не должен писать INFO: на телефоне это мегабайты лога."""
    with caplog.at_level(logging.DEBUG, logger="dmu.core.player"):
        client.get("/api/stream/tr_1", params=auth())

    records = [row for row in caplog.records if row.name == "dmu.core.player"]
    assert records, "сообщение должно остаться, но ниже уровнем"
    assert [row.levelname for row in records if row.levelno >= logging.INFO] == []


# --- D1: мёртвый туннель не должен держать запрос -----------------------------


def test_dead_peer_tunnel_falls_back_to_source(client, settings, source, monkeypatch):
    """Пир висит — ждём не дольше лимита и уходим в серверный источник.

    `_open_upstream` без таймаута держал мёртвый туннель 21 с на Windows и до
    127 с на Linux: телефон всё это время висел на «ищу трек…».
    """
    _give_peer_a_file(settings)

    async def hanging_open(tunnel_url: str, url_path: str, headers: dict[str, str]):
        await asyncio.sleep(5)
        return FakeClient(), FakeUpstream(chunks=(b"PEER",))

    monkeypatch.setattr(media, "_open_upstream", hanging_open)
    monkeypatch.setattr(player, "PEER_TIMEOUT", 0.05)

    started = time.monotonic()
    response = client.get("/api/stream/tr_1", params=auth())
    elapsed = time.monotonic() - started

    assert response.content == b"ID3", "после таймаута должен играть серверный источник"
    assert elapsed < 1.0, f"запрос держался {elapsed:.1f} с"


def test_rest_stream_gives_up_on_hanging_tunnel(client, settings, source, monkeypatch):
    """Subsonic-клиент не ждёт мёртвый туннель: по таймауту идём в источник.

    Раньше `/api/stream` уже так умел, а `/rest` нет — Tempus получал ошибку и
    тишину, хотя сервер мог достать трек сам.
    """
    _give_peer_a_file(settings)

    async def hanging_open(tunnel_url: str, url_path: str, headers: dict[str, str]):
        await asyncio.sleep(5)
        return FakeClient(), FakeUpstream(chunks=(b"PEER",))

    monkeypatch.setattr(media, "_open_upstream", hanging_open)
    monkeypatch.setattr(media, "PEER_TIMEOUT", 0.05)

    started = time.monotonic()
    response = client.get(
        "/rest/stream.view",
        params={**auth(), "id": "tr_1", "fallback": "1"},
        follow_redirects=False,
    )
    elapsed = time.monotonic() - started

    assert response.status_code == 302, "после таймаута источник отдаётся редиректом на CDN"
    assert response.headers["location"] == SOURCE_URL
    assert elapsed < 1.0, f"запрос держался {elapsed:.1f} с"


def test_rest_stream_without_fallback_flag_proxies_for_old_clients(client, monkeypatch):
    """Старые клиенты без `fallback=1` остаются на серверном прокси."""

    async def fake_open(url: str, headers: dict[str, str]):
        return FakeUpstream(chunks=(b"LEGACY",))

    monkeypatch.setattr(player, "_resolve_source", _fake_resolve())
    monkeypatch.setattr(player, "_open_source", fake_open)

    response = client.get("/rest/stream.view", params={**auth(), "id": "tr_1"}, follow_redirects=False)

    assert response.status_code == 200
    assert response.content == b"LEGACY"


def test_rest_stream_redirects_hitmo_to_cdn_with_fallback_flag(client, monkeypatch):
    """Клиент 0.1.50+ (`fallback=1`) получает 302 на CDN: звук идёт мимо VPS (E0)."""

    async def fake_open(url: str, headers: dict[str, str]):
        return FakeUpstream(chunks=(b"PROBE",))

    monkeypatch.setattr(player, "_resolve_source", _fake_resolve())
    monkeypatch.setattr(player, "_open_source", fake_open)

    response = client.get(
        "/rest/stream.view",
        params={**auth(), "id": "tr_1", "fallback": "1"},
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert response.headers["location"] == SOURCE_URL


def test_rest_stream_proxy_flag_proxies_hitmo_through_the_server(client, monkeypatch):
    """Гибридный фолбэк: `fallback=1&proxy=1` гонит HitMo через VPS, когда CDN недоступен клиенту."""

    async def fake_open(url: str, headers: dict[str, str]):
        return FakeUpstream(chunks=(b"PROXY",))

    monkeypatch.setattr(player, "_resolve_source", _fake_resolve())
    monkeypatch.setattr(player, "_open_source", fake_open)

    response = client.get(
        "/rest/stream.view",
        params={**auth(), "id": "tr_1", "fallback": "1", "proxy": "1"},
        follow_redirects=False,
    )

    assert response.status_code == 200
    assert response.content == b"PROXY"
    assert response.headers["content-type"] == "audio/mpeg"


def test_rest_stream_proxy_flag_forwards_range_requests(client, monkeypatch):
    """Перемотка/префетч в режиме прокси: Range клиента доходит до источника, 206 проходит."""
    seen: list[tuple[str, dict[str, str]]] = []

    async def fake_open(url: str, headers: dict[str, str]):
        seen.append((url, dict(headers)))
        return FakeUpstream(
            status_code=206,
            chunks=(b"MP3",),
            headers={"content-type": "audio/mpeg", "content-range": "bytes 0-2/100"},
        )

    monkeypatch.setattr(player, "_resolve_source", _fake_resolve())
    monkeypatch.setattr(player, "_open_source", fake_open)

    response = client.get(
        "/rest/stream.view",
        params={**auth(), "id": "tr_1", "fallback": "1", "proxy": "1"},
        headers={"Range": "bytes=0-2"},
    )

    assert response.status_code == 206
    assert response.content == b"MP3"
    assert response.headers["content-range"] == "bytes 0-2/100"
    assert seen == [(SOURCE_URL, {"range": "bytes=0-2"})]


def test_rest_stream_proxies_youtube_from_the_server(client, monkeypatch):
    """YouTube-ссылку клиенту отдавать нельзя: она живёт только с IP сервера."""

    async def youtube_source(_settings, track):
        return sources.Stream(
            track_id=track,
            provider="youtube",
            url="https://rr1.googlevideo.com/videoplayback?x=1",
            mime="audio/mp4",
        )

    async def fake_open(url: str, headers: dict[str, str]):
        return FakeUpstream(chunks=(b"FULL",))

    monkeypatch.setattr(player, "_resolve_source", youtube_source)
    monkeypatch.setattr(player, "_open_source", fake_open)

    response = client.get("/rest/stream.view", params={**auth(), "id": "tr_1"})

    assert response.status_code == 200
    assert response.content == b"FULL"
    assert response.headers["content-type"] == "audio/mpeg"


def test_rest_download_uses_cdn_by_default_and_proxy_flag(client, monkeypatch):
    """`download`: `fallback=1` — 302 на CDN; с `proxy=1` — поток через VPS."""

    async def fake_open(url: str, headers: dict[str, str]):
        return FakeUpstream(chunks=(b"FILE",))

    monkeypatch.setattr(player, "_resolve_source", _fake_resolve())
    monkeypatch.setattr(player, "_open_source", fake_open)

    direct = client.get(
        "/rest/download.view",
        params={**auth(), "id": "tr_1", "fallback": "1"},
        follow_redirects=False,
    )
    assert direct.status_code == 302
    assert direct.headers["location"] == SOURCE_URL

    proxied = client.get(
        "/rest/download.view",
        params={**auth(), "id": "tr_1", "fallback": "1", "proxy": "1"},
        follow_redirects=False,
    )
    assert proxied.status_code == 200
    assert proxied.content == b"FILE"


def test_rest_stream_redirects_even_when_the_probe_hangs(client, monkeypatch):
    """Проверка перед 302 не задерживает звук: не успела — отдаём адрес как есть."""

    async def hanging_open(url: str, headers: dict[str, str]):
        await asyncio.sleep(5)
        return FakeUpstream(chunks=(b"",))

    monkeypatch.setattr(player, "_resolve_source", _fake_resolve())
    monkeypatch.setattr(player, "_open_source", hanging_open)
    monkeypatch.setattr(player, "PROBE_TIMEOUT", 0.05)

    started = time.monotonic()
    response = client.get(
        "/rest/stream.view",
        params={**auth(), "id": "tr_1", "fallback": "1"},
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert response.headers["location"] == SOURCE_URL
    assert time.monotonic() - started < 1.0, "проба держала ответ"


def test_rest_stream_still_prefers_the_pc(client, settings, source, monkeypatch):
    """Если файл лежит на ПК, серверный источник не трогаем: это лишний поиск."""
    _give_peer_a_file(settings)

    async def fake_open(tunnel_url: str, url_path: str, headers: dict[str, str]):
        return FakeClient(), FakeUpstream(chunks=(b"PEER",))

    monkeypatch.setattr(media, "_open_upstream", fake_open)

    response = client.get("/rest/stream.view", params={**auth(), "id": "tr_1"})

    assert response.content == b"PEER"
    assert source["resolved"] == [], "серверный поиск не должен запускаться"


def test_rest_stream_reports_missing_source(client, monkeypatch):
    """Ни ПК, ни источника — честный код 70, а не зависание и не 500."""
    async def missing(_settings, track):
        raise SubsonicError(70, f"Источник не найден: {track}")

    monkeypatch.setattr(player, "_resolve_source", missing)

    body = client.get("/rest/stream.view", params={**auth(), "id": "tr_1"}).json()

    assert body["subsonic-response"]["error"]["code"] == 70


def test_open_upstream_closes_client_on_cancel(monkeypatch):
    """Отмена по таймауту не оставляет открытый клиент туннеля."""
    closed: list[bool] = []

    class Client:
        def __init__(self, **kwargs):
            pass

        def build_request(self, *args, **kwargs):
            return object()

        async def send(self, request, stream=True):
            raise asyncio.CancelledError()

        async def aclose(self) -> None:
            closed.append(True)

    monkeypatch.setattr(media.httpx, "AsyncClient", Client)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(media._open_upstream("http://127.0.0.1:1", "/stream/tr_1", {}))

    assert closed == [True], "клиент туннеля остался висеть"


def test_open_upstream_passes_connect_timeout(monkeypatch):
    """У клиента туннеля обязан быть конечный connect-timeout, а чтение — без.

    Без этого `httpx` ждёт мёртвый туннель дефолтные 5 с на каждом адресе, а с
    `timeout=None` — до 127 с; `wait_for` в маршруте спасает только часть пути.
    """
    recorded: dict = {}

    class Client:
        def __init__(self, **kwargs):
            recorded["timeout"] = kwargs.get("timeout")

        def build_request(self, *args, **kwargs):
            return object()

        async def send(self, request, stream=True):
            raise httpx.ConnectTimeout("нет ответа")

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(media.httpx, "AsyncClient", Client)

    with pytest.raises(SubsonicError):
        asyncio.run(media._open_upstream("http://127.0.0.1:1", "/stream/tr_1", {}))

    timeout = recorded["timeout"]
    assert timeout is not None, "timeout=None держит мёртвый туннель минутами"
    assert timeout.connect == media.CONNECT_TIMEOUT
    assert timeout.read is None, "чтение потока по времени не ограничиваем"


# --- D3: CDN HitMo из настроек ------------------------------------------------


def test_configured_cdn_is_used(tmp_path, secret_key, monkeypatch):
    """`DMU_HITMO_CDN` доходит и до `resolve`, и до `_follow`.

    Без этого настройка мёртвая: ссылка с настроенного CDN отклоняется как
    «чужой хост», и живой HitMo всегда уезжает на YouTube.
    """
    settings = Settings(
        db_path=tmp_path / "data" / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
        hitmo_cdn=("cdn.test",),
    )
    client = TestClient(create_app(settings), base_url="https://testserver")
    seed_track(settings.db_path)

    cdn_url = "https://cdn.test/music/2025/splin.mp3"
    calls = {"hitmo": 0, "opened": []}

    def fake_hitmo(artist, title, duration, *, mirrors):
        calls["hitmo"] += 1
        return sources.Candidate(
            provider=sources.PROVIDER_HITMO, url=cdn_url, mime="audio/mpeg"
        )

    async def fake_open(url: str, headers: dict[str, str]):
        calls["opened"].append(url)
        return FakeUpstream(chunks=(b"CDN",))

    monkeypatch.setattr(sources, "_resolve_hitmo", fake_hitmo)
    monkeypatch.setattr(sources, "_resolve_youtube", lambda *a, **k: None)
    monkeypatch.setattr(player, "_open_source", fake_open)
    sources._FAILURES.clear()

    response = client.get("/api/stream/tr_1", params=auth())

    assert response.content == b"CDN"
    assert calls["opened"] == [cdn_url], "CDN из настроек должен пройти allowlist в _follow"

    with connect(settings.db_path) as conn:
        row = conn.execute("SELECT url FROM source_streams WHERE track_id = 'tr_1'").fetchone()
    assert row is not None and row["url"] == cdn_url, "и resolve должен был принять этот CDN"

    # Второй клик — из кэша: строка с этим хостом не считается чужой.
    calls["opened"].clear()
    again = client.get("/api/stream/tr_1", params=auth())
    assert again.content == b"CDN"
    assert calls["hitmo"] == 1, "живая ссылка отдаётся из кэша, без нового поиска"


def test_source_error_hides_signed_url(monkeypatch):
    """Текст httpx содержит подписанный URL — в Subsonic-ответ он попасть не должен.

    Подпись googlevideo привязана к IP сервера и живёт часами: утечёт в тело
    ответа — утечёт в логи клиента и в чужие руки.
    """
    class Client:
        def __init__(self, **kwargs) -> None:
            pass

        def build_request(self, *args, **kwargs):
            return object()

        async def send(self, request, stream=True):
            raise httpx.ConnectError(
                "failed to connect https://rr1---sn-abc.googlevideo.com/videoplayback"
                "?expire=1&sig=SECRET&n=abc"
            )

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(player.httpx, "AsyncClient", Client)

    with pytest.raises(SubsonicError) as info:
        asyncio.run(player._open_source(SOURCE_URL, {}))

    message = str(info.value)
    for leak in ("sig=", "SECRET", "http", "googlevideo"):
        assert leak not in message, f"в ответ утекло: {leak}"


def test_open_source_keeps_shared_client_on_cancel(monkeypatch):
    """Отмена (`asyncio.wait_for`) не должна закрывать общий клиент источника.

    Раньше клиент создавался на запрос и его закрывали здесь же. Теперь он один
    на процесс: закрыть его на отмене — значит обнулить пул соединений и снова
    платить TLS на следующем клике.
    """
    closed: list[bool] = []

    class Client:
        def __init__(self, **kwargs) -> None:
            pass

        @property
        def is_closed(self) -> bool:
            return False

        def build_request(self, *args, **kwargs):
            return object()

        async def send(self, request, stream=True):
            raise asyncio.CancelledError()

        async def aclose(self) -> None:
            closed.append(True)

    monkeypatch.setattr(player.httpx, "AsyncClient", Client)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(player._open_source(SOURCE_URL, {}))

    assert closed == [], "общий клиент не закрываем на отмене одного запроса"


def test_open_source_keeps_shared_client_on_http_error(monkeypatch):
    """Сетевая ошибка не закрывает общий клиент — и не пересказывает URL."""
    closed: list[bool] = []

    class Client:
        def __init__(self, **kwargs) -> None:
            pass

        @property
        def is_closed(self) -> bool:
            return False

        def build_request(self, *args, **kwargs):
            return object()

        async def send(self, request, stream=True):
            raise httpx.ReadTimeout("timeout https://rr1.googlevideo.com/x?sig=SECRET")

        async def aclose(self) -> None:
            closed.append(True)

    monkeypatch.setattr(player.httpx, "AsyncClient", Client)

    with pytest.raises(SubsonicError):
        asyncio.run(player._open_source(SOURCE_URL, {}))

    assert closed == []


# --- CSRF: `/api/play` — не-GET под cookie ------------------------------------
def test_play_requires_csrf_for_cookie(client):
    """Cookie + POST без `X-DMU-CSRF` — 403; с заголовком — карточка заведена."""
    login(client)

    assert client.post("/api/play", json=CARD).status_code == 403

    response = client.post("/api/play", json=CARD, headers={"x-dmu-csrf": "1"})
    assert response.status_code == 200
    assert response.json()["stream"].startswith("/api/stream/")


# --- поиск не блокирует event loop --------------------------------------------


def test_server_source_does_not_block_event_loop(client, settings, monkeypatch):
    """Пока идёт синхронный `resolve`, сервер обязан отвечать на другие запросы.

    `resolve` держит `threading.Lock` и запускает `yt-dlp` до 60 с. Прямой
    вызов из корутины остановил бы весь event loop вместе с `/healthz`.
    """
    def slow_resolve(*args, **kwargs) -> sources.Stream:
        time.sleep(0.3)
        return sources.Stream(
            track_id="tr_1", provider="hitmo", url=SOURCE_URL, mime="audio/mpeg"
        )

    monkeypatch.setattr(player.sources, "resolve", slow_resolve)

    async def scenario() -> bool:
        ticked = asyncio.Event()

        async def ticker() -> None:
            await asyncio.sleep(0.05)
            ticked.set()

        task = asyncio.create_task(ticker())
        await player._resolve_source(settings, "tr_1")
        # Снимаем флаг сразу: если бы поиск держал loop, тикер не успел бы.
        ticked_during_search = ticked.is_set()
        await task
        return ticked_during_search

    assert asyncio.run(scenario()) is True
