"""Общие фикстуры тестов проекта."""

import pytest


@pytest.fixture
def anyio_backend() -> str:
    """Асинхронные тесты гоняем только на asyncio: trio нам не нужен."""
    return "asyncio"
