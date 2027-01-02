"""Веб-клиент: страница отдаётся, скрипты на месте, ничего не 404."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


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


def test_index_is_html(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "<title>DMU</title>" in response.text


@pytest.mark.parametrize("route", ["/", "/admin", "/invite/test-code"])
def test_exported_routes_and_chunks(client, route):
    html = client.get(route)
    assert html.status_code == 200
    assert "text/html" in html.headers["content-type"]
    chunks = re.findall(r'<script[^>]+src="(/_next/[^"]+)"', html.text)
    assert chunks
    for chunk in chunks:
        res = client.get(chunk)
        assert res.status_code == 200
        assert "javascript" in res.headers["content-type"]


def test_no_source_files_or_legacy_scripts(client):
    for path in ("/app.mjs", "/package.json", "/app/page.tsx", "/tests/server.py"):
        assert client.get(path).status_code == 404
