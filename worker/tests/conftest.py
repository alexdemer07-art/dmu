"""Тесты не должны подхватывать реальный worker/.env.

Иначе переменная из машины разработчика меняет ожидания тестов (например,
«порт туннеля не задан» становится ложью). Тесты на сам загрузчик включают
загрузку точечно через monkeypatch.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def no_real_dotenv(monkeypatch):
    monkeypatch.setenv("DMU_DOTENV", "0")
