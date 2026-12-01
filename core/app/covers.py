"""Кэш обложек на сервере.

Обложки маленькие (десятки КБ), поэтому их можно держать на VPS: телефон получает картинку
мгновенно, не скачивая трек, и не зависит от того, включён ли чей-то ПК.
Бюджет ограничен: при переполнении вытесняются самые давно использованные.

Главная тонкость — не одиночный запрос, а **всплеск**. Открыл список из 400 артистов —
клиент просит 400 обложек сразу, и наивная версия открывала 400 выгрузок с одного ядра:
половина не успевала за таймаут, сервер отвечал редиректом, и картинки появлялись через раз
(«то грузятся быстро, то их нет»). Поэтому здесь три ограничителя:

* **одна выгрузка на адрес** — повторные запросы той же обложки ждут общий результат;
* **MAX_PARALLEL_FETCHES** — общий семафор на сеть, остальное ждёт в очереди;
* **повтор один раз** — сетевая икота не должна стоить человеку картинки.

Клиент httpx общий и keep-alive: на всплеске это разница между 400 TLS-рукопожатиями и их
отсутствием.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path

import httpx

TIMEOUT_SECONDS = 10
# Отдельные таймауты: ждать соединение десять секунд бессмысленно (CDN отвечает сразу),
# а чтение готовой картинки можно подождать дольше.
_TIMEOUT = httpx.Timeout(connect=5.0, read=20.0, write=10.0, pool=10.0)

# Сколько обложек качаем одновременно. Шесть — безопасно для одного vCPU и заметно
# быстрее, чем по одной.
MAX_PARALLEL_FETCHES = 6
# Одна повторная попытка: чаще — это уже «источник лежит», а не «икота».
FETCH_ATTEMPTS = 2

# Всё сетевое привязано к event loop, а тесты создают свой на каждый тест.
_clients: dict[object, httpx.AsyncClient] = {}
_semaphores: dict[object, asyncio.Semaphore] = {}
# Общие выгрузки: ключ — (каталог кэша, адрес), значение — задача.
_inflight: dict[tuple[str, str], asyncio.Task[Path]] = {}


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


def _shared_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=_TIMEOUT,
            follow_redirects=True,
            limits=httpx.Limits(
                max_connections=MAX_PARALLEL_FETCHES,
                max_keepalive_connections=MAX_PARALLEL_FETCHES,
            ),
        )
        _clients[loop] = client
    return client


def _semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    semaphore = _semaphores.get(loop)
    if semaphore is None:
        semaphore = asyncio.Semaphore(MAX_PARALLEL_FETCHES)
        _semaphores[loop] = semaphore
    return semaphore


async def aclose() -> None:
    """Закрывает общие клиенты: нужен на остановке приложения и в тестах."""
    for client in list(_clients.values()):
        if not client.is_closed:
            await client.aclose()
    _clients.clear()
    _semaphores.clear()


async def fetch(url: str) -> bytes:
    """Одна сетевая попытка. Ретраи и лимиты — выше, в `_download`."""
    try:
        response = await _shared_client().get(url)
        response.raise_for_status()
        return response.content
    except httpx.HTTPError as exc:
        raise CoverError(f"не смог скачать обложку: {exc}") from exc


async def _download(url: str) -> bytes:
    """Выгрузка с повтором под общим семафором."""
    last: CoverError | None = None
    for _ in range(FETCH_ATTEMPTS):
        async with _semaphore():
            try:
                content = await fetch(url)
            except CoverError as exc:
                last = exc
                continue
        if content:
            return content
        last = CoverError("пустой ответ вместо картинки")
    raise last or CoverError("не смог скачать обложку")


async def _store(cache_dir: Path, url: str, path: Path, max_bytes: int) -> Path:
    content = await _download(url)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(content)
    tmp.replace(path)
    enforce_budget(cache_dir, max_bytes)
    return path


async def get_or_fetch(cache_dir: Path, url: str, max_bytes: int) -> Path:
    path = cache_path(cache_dir, url)
    if path.is_file() and path.stat().st_size > 0:
        touch(path)
        return path

    key = (str(cache_dir), url)
    task = _inflight.get(key)
    if task is None:
        task = asyncio.create_task(_store(cache_dir, url, path, max_bytes))
        _inflight[key] = task
        task.add_done_callback(lambda _finished: _inflight.pop(key, None))
    # `shield`: отмена одного ожидающего не должна убить общую выгрузку для остальных.
    return await asyncio.shield(task)
