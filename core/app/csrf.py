"""CSRF: почему cookie-сессии мало одной `SameSite=Lax`.

`SameSite=Lax` не пускает cookie в сторонний POST, но пропускает её при обычном
переходе по ссылке — а часть наших действий (пусть и по недоразумению, но)
живёт в GET, и «нажал ссылку в чужом чате» не должно ничего менять. Поэтому:

* всё, что меняет состояние, в вебе ходит только не-GET;
* не-GET запрос с cookie обязан нести заголовок `X-DMU-CSRF: 1`;
* запросы с `u`+`p`/`t`+`s` и Bearer заголовок не требуют: их браузер с чужого
  сайта не приложит сам, а значит и подделать их «фоновым» запросом нельзя.

Заголовок `X-DMU-CSRF` не входит в CORS-safelisted список: сторонняя страница
не сможет отправить его без preflight, а preflight мы не разрешаем. Это и есть
защита — не секрет в значении, а невозможность поставить сам заголовок.

Дубль через cookie (`dmu_csrf`) поддержан на будущее: если понадобится
привязать значение к сессии, сравнение уже написано и тестами покрыто.

Отдельный случай — вход и регистрация: cookie ещё нет, поэтому `X-DMU-CSRF`
требовать не с чего. Там работает проверка `Origin`/`Referer` (`origin_ok`):
браузер прикладывает `Origin` к любому POST сам, и по нему видно, чья страница
отправила форму. Без заголовка запрос пропускается — иначе curl и мобильные
клиенты не смогли бы войти.
"""

from __future__ import annotations

import hmac
from urllib.parse import urlsplit

from fastapi import Request

CSRF_HEADER = "x-dmu-csrf"
CSRF_COOKIE = "dmu_csrf"
CSRF_VALUE = "1"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})

CSRF_MESSAGE = "CSRF: не-GET запрос по cookie требует заголовок X-DMU-CSRF"
ORIGIN_MESSAGE = "CSRF: вход и регистрация принимаются только со своей страницы"


class CsrfError(Exception):
    """Запрос меняет состояние, но не доказал, что собран нашим же JS.

    Отдельный класс, а не `SubsonicError`: Subsonic-ошибки всегда уезжают с
    HTTP 200, а тут клиенту нужен именно 403 — иначе защита выглядит как успех.
    """

    status_code = 403

    def __init__(self, message: str = CSRF_MESSAGE) -> None:
        self.message = message
        super().__init__(message)


def needs_csrf(request: Request) -> bool:
    return request.method.upper() not in SAFE_METHODS


def csrf_ok(request: Request) -> bool:
    """Заголовок `X-DMU-CSRF: 1` либо совпадение с cookie `dmu_csrf`."""
    provided = request.headers.get(CSRF_HEADER)
    if not provided:
        return False
    if hmac.compare_digest(provided, CSRF_VALUE):
        return True
    expected = request.cookies.get(CSRF_COOKIE)
    return bool(expected) and hmac.compare_digest(provided, expected)


def check(request: Request) -> None:
    """Страховка для роутов, которые обошли общую зависимость авторизации."""
    if needs_csrf(request) and not csrf_ok(request):
        raise CsrfError()


def _netloc(url: str) -> str:
    """`https://music.example.ru/app` → `music.example.ru`. Пусто — если это не URL."""
    try:
        return urlsplit(url.strip()).netloc.casefold()
    except ValueError:
        return ""


def allowed_origins(request: Request, public_url: str = "") -> set[str]:
    """Хосты, с которых человек вправе прийти: адрес запроса, `Host` и `DMU_PUBLIC_URL`.

    Схему и порт не сравниваем отдельно — сравниваем `netloc`: за Caddy запрос
    приходит по http, а браузер видит https, и разница в схеме не должна
    превращаться в «чужой origin».

    `X-Forwarded-Host` намеренно не читаем: Caddy подменяет `Host` только если его
    об этом попросить, а сам заголовок подделывается кем угодно и без прокси.
    """
    hosts = {
        _netloc(public_url),
        _netloc(str(request.url)),
        _netloc(f"https://{request.headers.get('host') or ''}"),
    }
    hosts.discard("")
    return hosts


def origin_ok(request: Request, public_url: str = "") -> bool:
    """Пришёл ли не-GET запрос с нашей страницы, а не с чужой.

    Зачем отдельно от `X-DMU-CSRF`: у входа и регистрации ещё нет cookie, а
    значит и CSRF-заголовок требовать не с чего — форма логина должна работать
    без сессии. Но браузер сам прикладывает `Origin` к любому POST, и по нему
    видно, чья страница отправила форму.

    Нет заголовка — пропускаем: curl, мобильный клиент и воркер его не шлют, и
    блокировать их за это нельзя. Есть заголовок, но хост чужой (в том числе
    `null` из песочницы) — отказ: это уже чужая страница, а не наш клиент.
    """
    raw = request.headers.get("origin") or request.headers.get("referer")
    if not raw:
        return True
    if raw.strip().casefold() == "null":
        # `Origin: null` — песочница, file:// или data:. Своего адреса там нет.
        return False
    host = _netloc(raw)
    return bool(host) and host in allowed_origins(request, public_url)


def check_origin(request: Request, public_url: str = "") -> None:
    """403 на чужой `Origin`/`Referer`. Общий для входа и регистрации."""
    if not origin_ok(request, public_url):
        raise CsrfError(ORIGIN_MESSAGE)


__all__ = [
    "CSRF_COOKIE",
    "CSRF_HEADER",
    "CSRF_MESSAGE",
    "CSRF_VALUE",
    "ORIGIN_MESSAGE",
    "SAFE_METHODS",
    "CsrfError",
    "allowed_origins",
    "check",
    "check_origin",
    "csrf_ok",
    "needs_csrf",
    "origin_ok",
]
