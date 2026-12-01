"""Общие фикстуры тестов dmu-core.

Здесь же готовится окружение до импорта `app.main`: он создаёт приложение прямо
на импорте (`app = create_app()`), а значит читает `DMU_SECRET_KEY`, пароль
владельца и лезет в базу. Без этих переменных тесты либо упали бы на отсутствии
ключа или заглушке вместо пароля, либо писали бы в рабочий `core/data/dmu.db`.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

# 32 байта (hex). Не секрет: тестам нужен рабочий ключ AES-GCM, а не тайна.
TEST_SECRET_KEY = "9f2c1a7b4e8d0356c1b9a48e72d05f36ab7c9de103845f26b8c0a91d7e6f3428"
# Пароль импортного приложения. Не `changeme`: такой bootstrap отвергает.
IMPORT_PASSWORD = "import-only-password"

# Временный каталог на процесс: импортное приложение не должно трогать рабочую базу.
_IMPORT_DB = Path(tempfile.mkdtemp(prefix="dmu-tests-")) / "import.db"

os.environ.setdefault("DMU_SECRET_KEY", TEST_SECRET_KEY)
os.environ.setdefault("DMU_DB_PATH", str(_IMPORT_DB))
# Пароль владельца для импортного приложения: bootstrap больше не принимает
# `changeme` и пустую строку, а приложение создаётся прямо на импорте.
os.environ.setdefault("DMU_PASSWORD", IMPORT_PASSWORD)


@pytest.fixture()
def secret_key() -> str:
    """Ключ шифрования для Settings в тестах: без него не создаётся владелец."""
    return TEST_SECRET_KEY


@pytest.fixture()
def no_server_source(monkeypatch):
    """Откат `/rest/stream` на серверный источник не должен ходить в интернет.

    Фикстура подключается в файлах, где проверяется только маршрутизация на ПК:
    иначе «нет держателя» превращалось бы в настоящий поиск `yt-dlp`.
    """
    from app.routes import player
    from app.subsonic import SubsonicError

    async def missing(_request, track: str, **_kwargs):
        raise SubsonicError(70, f"Источник не найден: {track}")

    monkeypatch.setattr(player, "_play_from_source", missing)
