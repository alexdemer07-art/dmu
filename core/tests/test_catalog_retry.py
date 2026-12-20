"""Deezer-клиент: квота/5xx переживаются коротким повтором, ошибка не кэшируется."""

from __future__ import annotations

import httpx
import pytest

from app import catalog
from app.config import Settings
from app.db import connect
from app.main import create_app


@pytest.mark.anyio
async def test_deezer_retries_quota_body_and_then_succeeds(tmp_path, secret_key, monkeypatch):
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    create_app(settings)
    calls = {"n": 0}

    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    class FakeClient:
        is_closed = False

        def __init__(self, *args, **kwargs):
            pass

        async def get(self, url, params=None):
            calls["n"] += 1
            if calls["n"] == 1:
                return FakeResponse({"error": {"code": 4, "message": "Quota limit exceeded"}})
            return FakeResponse({"data": [{"id": 1}]})

    monkeypatch.setattr(catalog.httpx, "AsyncClient", FakeClient)
    payload = await catalog.deezer("/chart/0/tracks", {"limit": 1}, settings.db_path)
    assert payload == {"data": [{"id": 1}]}
    assert calls["n"] == 2
    # Успех закэширован: второй вызов не ходит в сеть.
    again = await catalog.deezer("/chart/0/tracks", {"limit": 1}, settings.db_path)
    assert again == {"data": [{"id": 1}]}
    assert calls["n"] == 2


@pytest.mark.anyio
async def test_deezer_gives_up_after_retries_and_does_not_cache_failure(
    tmp_path, secret_key, monkeypatch
):
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    create_app(settings)
    calls = {"n": 0}

    class BoomClient:
        is_closed = False

        def __init__(self, *args, **kwargs):
            pass

        async def get(self, url, params=None):
            calls["n"] += 1
            raise httpx.ConnectError("boom")

    monkeypatch.setattr(catalog.httpx, "AsyncClient", BoomClient)
    with pytest.raises(catalog.CatalogError):
        await catalog.deezer("/artist/1/top", {}, settings.db_path)
    assert calls["n"] == 3
    with connect(settings.db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM catalog_cache WHERE key LIKE '/artist/1/top%'"
        ).fetchone()
    assert row is None


@pytest.mark.anyio
async def test_deezer_caps_concurrent_requests(tmp_path, secret_key, monkeypatch):
    """Веер запросов к Deezer ограничен семафором: сто клиентов разом кладут VPS."""
    import asyncio

    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user="tester",
        password="secret",
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    create_app(settings)
    active = 0
    peak = 0

    class SlowResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"data": []}

    class SlowClient:
        is_closed = False

        def __init__(self, *args, **kwargs):
            pass

        async def get(self, url, params=None):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            assert active <= catalog.MAX_CONCURRENT_REQUESTS
            await asyncio.sleep(0.01)
            active -= 1
            return SlowResponse()

    monkeypatch.setattr(catalog.httpx, "AsyncClient", SlowClient)
    await asyncio.gather(
        *[
            catalog.deezer(f"/artist/{index}/albums", {}, settings.db_path)
            for index in range(20)
        ]
    )
    assert peak <= catalog.MAX_CONCURRENT_REQUESTS
