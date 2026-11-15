"""Кэш обложек: повторное использование и вытеснение по бюджету."""

from __future__ import annotations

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
