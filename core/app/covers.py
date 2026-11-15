"""Кэш обложек на сервере.

Обложки маленькие (десятки КБ), поэтому их можно держать на VPS: телефон получает картинку
мгновенно, не скачивая трек, и не зависит от того, включён ли чей-то ПК.
Бюджет ограничен: при переполнении вытесняются самые давно использованные.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import httpx

TIMEOUT_SECONDS = 10


class CoverError(Exception):
    pass


def _key(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()


def cache_path(cache_dir: Path, url: str) -> Path:
    return cache_dir / f"{_key(url)}.img"


def touch(path: Path) -> None:
    """Обновляет время использования: по нему выбираем, что вытеснить."""
    try:
        os.utime(path, None)
    except OSError:
        pass


def enforce_budget(cache_dir: Path, max_bytes: int) -> int:
    """Удаляет самые старые файлы, пока кэш не влезет в бюджет. Возвращает, сколько удалил."""
    if not cache_dir.is_dir():
        return 0

    files = sorted(
        (path for path in cache_dir.iterdir() if path.is_file()),
        key=lambda path: path.stat().st_mtime,
    )
    total = sum(path.stat().st_size for path in files)
    removed = 0
    for path in files:
        if total <= max_bytes:
            break
        size = path.stat().st_size
        path.unlink(missing_ok=True)
        total -= size
        removed += 1
    return removed


async def fetch(url: str) -> bytes:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=True) as client:
            response = await client.get(url)
            response.raise_for_status()
            return response.content
    except httpx.HTTPError as exc:
        raise CoverError(f"не смог скачать обложку: {exc}") from exc


async def get_or_fetch(cache_dir: Path, url: str, max_bytes: int) -> Path:
    path = cache_path(cache_dir, url)
    if path.is_file() and path.stat().st_size > 0:
        touch(path)
        return path

    content = await fetch(url)
    if not content:
        raise CoverError("пустой ответ вместо картинки")

    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(content)
    tmp.replace(path)
    enforce_budget(cache_dir, max_bytes)
    return path
