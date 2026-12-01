"""Лимиты попыток входа, регистрации и Subsonic-пути.

Зачем: пароль проверяется scrypt'ом (~16 МБ и десятки миллисекунд), поэтому
перебор — это ещё и способ уронить сервис на 1 vCPU. Один аккаунт не должен
принимать бесконечные «неверный пароль», даже если пароль в итоге хороший.

Окно фиксированное, счётчики в памяти процесса. Это осознанно скромно: сервис
один, рестарт сбрасывает счётчики, а распределённого состояния на VPS не будет.
Лимит не заменяет нормальный пароль — он только растягивает перебор во времени.

Успешная попытка счётчик сбрасывает: иначе человек, ошибшийся три раза утром,
получал бы отказ вечером.
"""

from __future__ import annotations

import time
from typing import Callable

# Сколько ключей держим. Перебор логинов не должен превращаться в утечку памяти.
MAX_KEYS = 2048

DEFAULT_LOGIN_LIMIT = 10
DEFAULT_LOGIN_WINDOW = 300
# Регистрация дороже по последствиям (создаёт учётку), но дешевле по CPU:
# валидный инвайт всё равно один, а мусорные коды отсекаются до scrypt.
DEFAULT_REGISTER_LIMIT = 30
DEFAULT_REGISTER_WINDOW = 300
# Subsonic-путь (`/rest`) — тот же порог, что у веба: это один и тот же пароль.
DEFAULT_REST_LOGIN_LIMIT = DEFAULT_LOGIN_LIMIT
DEFAULT_REST_LOGIN_WINDOW = DEFAULT_LOGIN_WINDOW
# «Моя волна»: холодный запрос — это до десятка адресов в Deezer. Человеку 60
# обновлений за пять минут хватает с запасом, а скрипт такой лимит не переживёт.
DEFAULT_WAVE_LIMIT = 60
DEFAULT_WAVE_WINDOW = 300
# Замеры прослушивания: клиент шлёт пакет раз в 30 секунд, то есть два в минуту.
# Сто двадцать — это шестидесятикратный запас, но он ловит цикл «пришли 5000
# пакетов и нарисуй себе тысячу часов» без всякой логики в базе.
DEFAULT_LISTEN_LIMIT = 120
DEFAULT_LISTEN_WINDOW = 60

# Кому можно верить в `X-Forwarded-For`. Заголовок подделывается кем угодно,
# поэтому читаем его только когда запрос пришёл от нашего же прокси: Caddy на
# VPS — это loopback, docker-сеть — 172.18.0.1. Остальным верим по факту
# соединения, иначе любой клиент выбирал бы себе IP и обходил лимит.
TRUSTED_PROXIES: tuple[str, ...] = ("127.0.0.1", "172.18.0.1")


def client_host(request) -> str:
    """Настоящий адрес клиента или `unknown`.

    Принимает что угодно с `client.host` и `headers`: так функция остаётся
    чистой и проверяется без FastAPI.
    """
    peer = getattr(getattr(request, "client", None), "host", None) or "unknown"
    if peer in TRUSTED_PROXIES:
        forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        if forwarded:
            return forwarded
    return peer


class AttemptLimiter:
    """Счётчик попыток на ключ в пределах окна."""

    def __init__(
        self,
        limit: int,
        window_seconds: int,
        *,
        max_keys: int = MAX_KEYS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if limit < 1:
            raise ValueError("limit должен быть >= 1")
        self.limit = limit
        self.window = window_seconds
        self.max_keys = max_keys
        self._clock = clock
        self._hits: dict[str, tuple[float, int]] = {}

    def _prune(self, now: float) -> None:
        expired = [key for key, (start, _) in self._hits.items() if now - start >= self.window]
        for key in expired:
            self._hits.pop(key, None)

    def _enforce_size(self, keep: str) -> None:
        """Держим словарь в разумных рамках, не выбрасывая только что тронутый ключ."""
        while len(self._hits) > self.max_keys:
            victims = [key for key in self._hits if key != keep]
            if not victims:
                return
            oldest = min(victims, key=lambda key: self._hits[key][0])
            self._hits.pop(oldest, None)

    def allow(self, key: str) -> bool:
        """Считает попытку и говорит, можно ли её продолжать."""
        now = self._clock()
        self._prune(now)
        start, count = self._hits.get(key, (now, 0))
        count += 1
        self._hits[key] = (start, count)
        self._enforce_size(key)
        return count <= self.limit

    def left(self, key: str) -> int:
        """Сколько попыток осталось. Нужно только тестам и диагностике."""
        now = self._clock()
        start, count = self._hits.get(key, (now, 0))
        if now - start >= self.window:
            return self.limit
        return max(0, self.limit - count)

    def forget(self, key: str) -> None:
        self._hits.pop(key, None)


__all__ = [
    "DEFAULT_LISTEN_LIMIT",
    "DEFAULT_LISTEN_WINDOW",
    "DEFAULT_LOGIN_LIMIT",
    "DEFAULT_LOGIN_WINDOW",
    "DEFAULT_REGISTER_LIMIT",
    "DEFAULT_REGISTER_WINDOW",
    "DEFAULT_REST_LOGIN_LIMIT",
    "DEFAULT_REST_LOGIN_WINDOW",
    "DEFAULT_WAVE_LIMIT",
    "DEFAULT_WAVE_WINDOW",
    "MAX_KEYS",
    "TRUSTED_PROXIES",
    "AttemptLimiter",
    "client_host",
]
