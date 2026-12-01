"""Кэш обложек: повторное использование и вытеснение по бюджету."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from app import covers


@pytest.mark.anyio
async def test_second_request_does_not_fetch(tmp_path, monkeypatch):
    calls = []

    async def fake_fetch(url: str) -> bytes:
        calls.append(url)
        return b"image-bytes"

    monkeypatch.setattr(covers, "fetch", fake_fetch)

    first = await covers.get_or_fetch(tmp_path, "https://cdn/a.jpg", 1024 * 1024)
    second = await covers.get_or_fetch(tmp_path, "https://cdn/a.jpg", 1024 * 1024)

    assert first == second
    assert first.read_bytes() == b"image-bytes"
    assert calls == ["https://cdn/a.jpg"]


@pytest.mark.anyio
async def test_empty_response_is_an_error(tmp_path, monkeypatch):
    async def empty_fetch(url: str) -> bytes:
        return b""

    monkeypatch.setattr(covers, "fetch", empty_fetch)

    with pytest.raises(covers.CoverError):
        await covers.get_or_fetch(tmp_path, "https://cdn/empty.jpg", 1024)


def test_budget_evicts_oldest(tmp_path):
    old = tmp_path / "old.img"
    new = tmp_path / "new.img"
    old.write_bytes(b"x" * 100)
    new.write_bytes(b"x" * 100)
    os.utime(old, (1_000_000, 1_000_000))
    os.utime(new, (2_000_000, 2_000_000))

    removed = covers.enforce_budget(tmp_path, max_bytes=150)

    assert removed == 1
    assert not old.exists()
    assert new.exists()


def test_budget_keeps_everything_when_it_fits(tmp_path):
    (tmp_path / "a.img").write_bytes(b"x" * 10)
    assert covers.enforce_budget(tmp_path, max_bytes=1024) == 0


def test_cache_path_is_stable():
    first = covers.cache_path(Path("/tmp"), "https://cdn/a.jpg")
    second = covers.cache_path(Path("/tmp"), "https://cdn/a.jpg")
    assert first == second
    assert first.suffix == ".img"


# --- всплески запросов (баг «то грузится, то нет») ----------------------------
#
# Список из 400 артистов на холодном кэше открывал сотни параллельных выгрузок
# с одного ядра: половина не успевала за таймаут, сервер отдавал 302, и картинки
# появлялись через раз. Лечится тем же, чем любой всплеск: одна выгрузка на
# адрес, ограничение параллельности и один повтор.


@pytest.mark.anyio
async def test_concurrent_requests_for_one_cover_fetch_it_once(tmp_path, monkeypatch):
    calls: list[str] = []

    async def slow_fetch(url: str) -> bytes:
        calls.append(url)
        await asyncio.sleep(0.05)
        return b"image-bytes"

    monkeypatch.setattr(covers, "fetch", slow_fetch)

    results = await asyncio.gather(
        *(covers.get_or_fetch(tmp_path, "https://cdn/same.jpg", 1024) for _ in range(5))
    )

    assert len(set(results)) == 1
    assert calls == ["https://cdn/same.jpg"], "одну и ту же обложку качаем один раз"


@pytest.mark.anyio
async def test_transient_failure_is_retried(tmp_path, monkeypatch):
    attempts: list[str] = []

    async def flaky_fetch(url: str) -> bytes:
        attempts.append(url)
        if len(attempts) == 1:
            raise covers.CoverError("timeout")
        return b"image-bytes"

    monkeypatch.setattr(covers, "fetch", flaky_fetch)

    path = await covers.get_or_fetch(tmp_path, "https://cdn/flaky.jpg", 1024)

    assert path.read_bytes() == b"image-bytes"
    assert len(attempts) == 2, "одна сетевая икота не должна стоить картинки"


@pytest.mark.anyio
async def test_burst_is_bounded(tmp_path, monkeypatch):
    """Параллельные выгрузки ограничены: иначе 400 картинок душат одно ядро."""
    running = 0
    peak = 0

    async def measured_fetch(url: str) -> bytes:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.02)
        running -= 1
        return b"image-bytes"

    monkeypatch.setattr(covers, "fetch", measured_fetch)

    await asyncio.gather(
        *(
            covers.get_or_fetch(tmp_path, f"https://cdn/burst-{index}.jpg", 1024)
            for index in range(30)
        )
    )

    assert peak <= covers.MAX_PARALLEL_FETCHES, f"пик выгрузок {peak}"
