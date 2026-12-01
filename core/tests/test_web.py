"""Веб-клиент: страница отдаётся, скрипты на месте, ничего не 404."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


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


def test_index_loads_module_script(client):
    """Если скрипт переименовать и забыть поправить HTML — страница станет мёртвой."""
    html = client.get("/").text
    assert "./app.mjs" in html
    assert "type=\"module\"" in html


def test_app_and_lib_are_served(client):
    for path in ("/app.mjs", "/lib.mjs"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "javascript" in response.headers["content-type"], path


def test_app_imports_lib(client):
    app_js = client.get("/app.mjs").text
    assert "from './lib.mjs'" in app_js


def test_no_inline_script_left(client):
    """Логика должна жить в модулях, иначе её нельзя протестировать."""
    html = client.get("/").text
    assert "<script>" not in html


def test_all_files_referenced_by_html_exist():
    """HTML подключает app.mjs, тот импортирует lib.mjs — оба должны существовать."""
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert "app.mjs" in html, "app.mjs не подключён в index.html"

    for name in ("app.mjs", "lib.mjs", "listen.mjs"):
        path = WEB_DIR / name
        assert path.is_file(), f"{name} отсутствует"
        assert path.stat().st_size > 0, f"{name} пустой"


def test_admin_page_is_served(client):
    """Дашборд — тот же сервис, отдельным путём: без DNS и нового сертификата."""
    response = client.get("/admin")

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "/admin.mjs" in response.text
    assert "<title>" in response.text


def test_admin_assets_are_served(client):
    for path in ("/admin.mjs", "/listen.mjs"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "javascript" in response.headers["content-type"], path


def test_admin_assets_exist():
    for name in ("admin.html", "admin.mjs", "listen.mjs"):
        path = WEB_DIR / name
        assert path.is_file(), f"{name} отсутствует"
        assert path.stat().st_size > 0, f"{name} пустой"
