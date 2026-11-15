"""scrypt под MemoryMax=200M: параллелизм проверки пароля ограничен семафором.

Один вызов scrypt(n=2^14, r=8) — это ~16 МБ. Дюжина одновременных логинов
выедает память сервиса и получает OOM-kill вместо кода 40. Поэтому дорогой
вызов идёт через `threading.BoundedSemaphore`, и здесь мы проверяем, что он
именно ограничивает, а не просто существует.
"""

from __future__ import annotations

import threading
import time

from app import security


def test_scrypt_concurrency_is_bounded(monkeypatch):
    lock = threading.Lock()
    state = {"now": 0, "max": 0}
    real_scrypt = security.hashlib.scrypt

    def slow_scrypt(*args, **kwargs):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        try:
            # Без паузы потоки успевают разойтись и тест ничего не докажет.
            time.sleep(0.01)
            return real_scrypt(*args, **kwargs)
        finally:
            with lock:
                state["now"] -= 1

    encoded = security.hash_password("pw-before-patch")
    monkeypatch.setattr(security.hashlib, "scrypt", slow_scrypt)

    results: list[bool] = []

    def check() -> None:
        results.append(security.verify_password("pw-before-patch", encoded))

    threads = [
        threading.Thread(target=check) for _ in range(security.SCRYPT_CONCURRENCY * 3)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == security.SCRYPT_CONCURRENCY * 3
    assert all(results), "очередь не должна ломать проверку пароля"
    assert state["max"] <= security.SCRYPT_CONCURRENCY, (
        f"одновременных scrypt было {state['max']}: семафор не держит"
    )


def test_scrypt_concurrency_leaves_memory_headroom():
    """3 × 16 МБ поверх 37 МБ сервиса — заведомо меньше лимита юнита в 200 МБ."""
    assert 2 <= security.SCRYPT_CONCURRENCY <= 4


def test_hash_and_verify_roundtrip():
    encoded = security.hash_password("пароль-с-кириллицей")
    assert encoded.startswith("scrypt$")
    assert security.verify_password("пароль-с-кириллицей", encoded) is True
    assert security.verify_password("другой", encoded) is False
    assert security.verify_password("что угодно", None) is False
    assert security.verify_password("что угодно", "мусор") is False
