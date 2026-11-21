"""PWA: манифест, иконки и service worker.

Проверяем то, что ломается тихо: браузер не скажет «у тебя невалидный манифест»,
он просто не предложит установку. Поэтому JSON разбираем здесь, а размеры иконок
читаем прямо из IHDR — картинки генерируются скриптом, и он же проверяется.
"""

from __future__ import annotations

import importlib.util
import json
import re
import struct
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
CORE_DIR = WEB_DIR.parent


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
    return TestClient(create_app(settings))


def manifest() -> dict:
    return json.loads((WEB_DIR / "manifest.webmanifest").read_text(encoding="utf-8"))


def shell_from_sw() -> list[str]:
    source = (WEB_DIR / "sw.js").read_text(encoding="utf-8")
    block = re.search(r"const SHELL = \[(.*?)\];", source, re.S)
    assert block, "в sw.js нет списка SHELL"
    return re.findall(r"'([^']+)'", block.group(1))


def shell_from_lib() -> list[str]:
    source = (WEB_DIR / "lib.mjs").read_text(encoding="utf-8")
    block = re.search(r"SHELL_PATHS = Object\.freeze\(\[(.*?)\]\);", source, re.S)
    assert block, "в lib.mjs нет SHELL_PATHS"
    return re.findall(r"'([^']+)'", block.group(1))


# --- манифест -------------------------------------------------------------


def test_manifest_is_valid_json():
    data = manifest()
    assert data["name"]
    assert data["short_name"]
    assert data["start_url"] == "/"
    assert data["display"] == "standalone"
    assert data["theme_color"].startswith("#")
    assert data["background_color"].startswith("#")


def test_manifest_declares_both_icon_sizes():
    icons = manifest()["icons"]
    sizes = {icon["sizes"] for icon in icons}

    assert {"192x192", "512x512"} <= sizes
    for icon in icons:
        # Файл должен существовать: манифест со ссылкой в никуда не устанавливается.
        path = WEB_DIR / icon["src"].lstrip("/")
        assert path.is_file(), icon["src"]
        assert icon["type"] == "image/png"


def test_icons_are_real_png_of_declared_size():
    for size in (192, 512):
        data = (WEB_DIR / "icons" / f"icon-{size}.png").read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n"), f"icon-{size}.png не PNG"
        width, height = struct.unpack(">II", data[16:24])
        assert (width, height) == (size, size)


def _pixels(data: bytes) -> bytes:
    """Сырые RGBA из PNG: читаем только IDAT, остальное нам не нужно."""
    offset = 8
    chunks = bytearray()
    while offset < len(data):
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        kind = data[offset + 4 : offset + 8]
        if kind == b"IDAT":
            chunks += data[offset + 8 : offset + 8 + length]
        offset += 12 + length
    return zlib.decompress(bytes(chunks))


def test_icons_are_not_blank():
    """Иконка не должна быть сплошным фоном: иначе её не отличить от дырки."""
    for size in (192, 512):
        raw = _pixels((WEB_DIR / "icons" / f"icon-{size}.png").read_bytes())
        stride = size * 4
        colors: set[bytes] = set()
        # Каждый четвёртый пиксель: для «залито одним цветом» этого хватает,
        # а полный перебор 512×512 в тесте — лишняя секунда.
        for row in range(size):
            line = raw[row * (stride + 1) + 1 : (row + 1) * (stride + 1)]
            colors.update(line[offset : offset + 3] for offset in range(0, stride, 16))
        assert len(colors) >= 2, f"icon-{size}.png залита одним цветом"



# --- service worker -------------------------------------------------------


def test_service_worker_is_served_as_javascript(client):
    response = client.get("/sw.js")

    assert response.status_code == 200
    # С text/plain браузер регистрацию отклонит, и офлайна не будет.
    assert response.headers["content-type"].split(";")[0] == "text/javascript"
    # Без no-cache старая версия воркера живёт в браузере месяцами.
    assert "no-cache" in response.headers.get("cache-control", "")


def test_manifest_is_served_with_manifest_type(client):
    response = client.get("/manifest.webmanifest")

    assert response.status_code == 200
    assert response.headers["content-type"].split(";")[0] == "application/manifest+json"


def test_shell_modules_are_revalidated_on_every_reload(client):
    """Телефон не должен показывать вчерашний JS из эвристического кэша.

    WebView и браузер кэшируют ответ без `cache-control` по своей эвристике
    (доля от возраста файла). После фикса в `app.mjs` человек перезапускал
    приложение и получал старый код — это выглядело как «ничего не исправили».
    """
    for path in ("/app.mjs", "/lib.mjs", "/cache.mjs", "/"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "no-cache" in response.headers.get("cache-control", ""), path


def test_service_worker_versions_its_cache(client):
    source = client.get("/sw.js").text
    assert "CACHE" in source.upper()
    # Версия должна быть строкой-константой, иначе старый кэш не вытеснится.
    assert re.search(r"const VERSION = '[^']+'", source)


def test_service_worker_never_caches_api_or_audio():
    paths = shell_from_sw()

    for path in paths:
        assert not path.startswith("/api"), path
        assert not path.startswith("/rest"), path
        assert not path.endswith((".mp3", ".flac", ".m4a")), path
    source = (WEB_DIR / "sw.js").read_text(encoding="utf-8")
    # Даже случайно: префиксы запрета перечислены явно.
    assert "'/api/'" in source
    assert "'/rest/'" in source


def test_shell_lists_match_between_worker_and_lib():
    """Список оболочки живёт в двух местах (SW не умеет импортировать модули)."""
    assert shell_from_sw() == shell_from_lib()


def test_shell_contains_page_and_modules():
    paths = shell_from_sw()
    for required in ("/", "/app.mjs", "/lib.mjs", "/manifest.webmanifest"):
        assert required in paths


# --- страница и регистрация ----------------------------------------------


def test_index_links_manifest_and_icons(client):
    html = client.get("/").text

    assert 'rel="manifest" href="/manifest.webmanifest"' in html
    assert "apple-touch-icon" in html
    assert 'name="theme-color"' in html


def test_app_registers_service_worker(client):
    source = client.get("/app.mjs").text
    assert "serviceWorker" in source
    assert "/sw.js" in source


def test_index_files_are_committed():
    """Оболочка целиком в репозитории: без неё офлайн-кэш пуст."""
    for name in ("index.html", "app.mjs", "lib.mjs", "sw.js", "manifest.webmanifest"):
        path = WEB_DIR / name
        assert path.is_file(), name
        assert path.stat().st_size > 0, name


def test_generated_icons_match_script():
    """Иконки не правят руками: скрипт должен подтверждать размеры."""
    path = CORE_DIR / "scripts" / "make_icons.py"
    spec = importlib.util.spec_from_file_location("dmu_make_icons", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.check_icons() == []
