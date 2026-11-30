"""Оболочка ответов Subsonic и проверка логина.

Формат: {"subsonic-response": {"status": "ok" | "failed", ...}}.
HTTP-код всегда 200, ошибки — внутри тела, как ждёт любой Subsonic-клиент.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time

from fastapi import Request
from fastapi.responses import JSONResponse

from .config import Settings
from .csrf import CsrfError, csrf_ok, needs_csrf
from .db import connect
from .limits import client_host
from .security import SecretKeyError, decrypt_secret, load_key, subsonic_token, verify_password
from .sessions import (
    SESSION_COOKIE,
    SESSION_KIND_DEVICE,
    SESSION_KIND_WEB,
    session_principal,
)
from .users import Principal, owner_row, principal, user_by_username

logger = logging.getLogger("dmu.core.auth")

API_VERSION = "1.15.0"
SERVER_VERSION = "0.1.0"
SERVER_TYPE = "dmu"

# Текст для «попыток слишком много». Код остаётся 40, как у неверного пароля:
# отдельный код рассказал бы подбирающему, что логин существует и заперт.
TOO_MANY_ATTEMPTS = "Too many failed attempts, try again later"

# Способы аутентификации. Значение живёт в `request.state.auth_kind`: от него
# зависит, нужен ли CSRF-заголовок (нужен только для cookie).
AUTH_QUERY = "query"
AUTH_TOKEN = "token"
AUTH_COOKIE = "cookie"

# Как часто обновляем `last_login_at`. Каждый запрос — это запись в SQLite,
# а аудиопоток авторизуется тем же способом.
LAST_LOGIN_TOUCH_SECONDS = 300

# scrypt — это ~40 мс на ноутбуке и заметно больше на 1 vCPU, а пароль приходит
# в каждом запросе: клиент, пульс сигналинга и обложки носят его с собой.
# Поэтому успешную проверку запоминаем на пять минут. Ключ включает id, хеш
# пароля и соль процесса: смена пароля сразу промахивается мимо кеша.
PASSWORD_CACHE_TTL = 300
PASSWORD_CACHE_MAX = 256
_PASSWORD_CACHE_SALT = os.urandom(32)
_password_cache: dict[str, float] = {}

# Коды из спецификации Subsonic. Используем только те, что реально нужны.
ERROR_MESSAGES = {
    0: "A generic error",
    10: "Required parameter is missing",
    20: "Incompatible Subsonic REST protocol version",
    30: "Incompatible Subsonic REST protocol version. Server must upgrade",
    40: "Wrong username or password",
    41: "Token authentication not supported for LDAP users",
    50: "User is not authorized for the given operation",
    70: "The requested data was not found",
}


class SubsonicError(Exception):
    def __init__(self, code: int, message: str | None = None) -> None:
        self.code = code
        self.message = message or ERROR_MESSAGES.get(code, "Unknown error")
        super().__init__(self.message)


def safe_eq(left: str, right: str) -> bool:
    """Сравнение без утечки по времени.

    hmac.compare_digest падает с TypeError на строках с не-ASCII символами —
    поэтому сравниваем байты. Иначе кириллический пароль в URL даёт 500.
    """
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def _password_ok(row, password: str) -> bool:
    """Проверка пароля с кешем: scrypt дорог, а пароль приходит в каждом запросе."""
    key = hashlib.sha256(
        _PASSWORD_CACHE_SALT + b"|" + password.encode("utf-8")
    ).hexdigest()
    key = f"{row['id']}:{row['password_hash']}:{key}"

    checked = _password_cache.get(key)
    now = time.monotonic()
    if checked is not None and now - checked < PASSWORD_CACHE_TTL:
        return True

    if not verify_password(password, row["password_hash"]):
        return False
    if len(_password_cache) >= PASSWORD_CACHE_MAX:
        _password_cache.clear()
    _password_cache[key] = now
    return True


def envelope(payload: dict | None = None) -> dict:
    body: dict = {
        "status": "ok",
        "version": API_VERSION,
        "type": SERVER_TYPE,
        "serverVersion": SERVER_VERSION,
    }
    if payload:
        body.update(payload)
    return {"subsonic-response": body}


def ok(payload: dict | None = None, headers: dict | None = None) -> JSONResponse:
    # charset обязателен: без него часть клиентов читает кириллицу как latin-1.
    return JSONResponse(
        envelope(payload), headers=headers, media_type="application/json; charset=utf-8"
    )


def fail(code: int, message: str | None = None) -> JSONResponse:
    return error_response(code, message)


def error_response(code: int, message: str | None = None) -> JSONResponse:
    body = envelope()
    body["subsonic-response"] = {
        "status": "failed",
        "version": API_VERSION,
        "type": SERVER_TYPE,
        "serverVersion": SERVER_VERSION,
        "error": {"code": code, "message": message or ERROR_MESSAGES.get(code, "Unknown error")},
    }
    return JSONResponse(body, media_type="application/json; charset=utf-8")


def make_auth_dependency(settings: Settings):
    """Проверяет `u` + (`p` | `t`+`s`) и возвращает принципала.

    Неизвестный логин, неверный пароль и отключённый пользователь отвечают
    одинаково (код 40): клиент не должен узнать, что такая учётка существует.

    У `/api` есть третий способ — cookie `dmu_session` из веба. `/rest` его не
    принимает: Subsonic-клиенты и воркер ходят с `u`/`p` или Bearer, и менять
    их поведение из-за веба нельзя. Там же, где cookie принята, не-GET запрос
    обязан нести CSRF-заголовок — см. `csrf.py`.

    Неудачные попытки считаются по логину и по адресу клиента (см. `limits.py`):
    без этого `/rest` был бы способом перебирать пароль мимо всех лимитов веба.
    Успешная проверка счётчики сбрасывает, поэтому Tempus и воркер, которые
    ходят с верным паролем в каждом запросе, ограничения не чувствуют.
    """

    def require_auth(request: Request) -> Principal:
        who, kind = _resolve(request)
        request.state.principal = who
        request.state.auth_kind = kind
        if kind == AUTH_COOKIE and needs_csrf(request) and not csrf_ok(request):
            # Не Subsonic-ошибка: клиент должен получить именно 403.
            raise CsrfError()
        return who

    def _limiter(request: Request):
        # В тестах и в чужих приложениях атрибута может не быть: без него
        # авторизация обязана работать, а не падать.
        return getattr(request.app.state, "rest_login_limiter", None)

    def _resolve(request: Request) -> tuple[Principal, str]:
        who = _from_bearer(request)
        if who is not None:
            return who, AUTH_TOKEN

        if _accepts_cookie(request):
            who = _from_cookie(request)
            if who is not None:
                return who, AUTH_COOKIE

        return _from_credentials(request), AUTH_QUERY

    def _accepts_cookie(request: Request) -> bool:
        """Cookie — только для нашего API. `/rest` живёт по контракту Subsonic."""
        path = request.url.path
        return path == "/api" or path.startswith("/api/")

    def _from_cookie(request: Request) -> Principal | None:
        token = request.cookies.get(SESSION_COOKIE)
        if not token:
            return None
        with connect(settings.db_path) as conn:
            who = session_principal(conn, token)
        if who is None:
            # Просроченная или отозванная сессия — это «не вошёл», а не «нет u».
            raise SubsonicError(40)
        return who

    def _from_bearer(request: Request) -> Principal | None:
        """`Authorization: Bearer` — сервисный токен владельца или токен устройства.

        Нативные клиенты (Android/Windows) входят один раз и носят device-токен
        вместо пароля в каждом запросе: он живёт в `sessions` (`kind=device`),
        отзывается удалением строки и не требует обратимого пароля.
        """
        header = request.headers.get("authorization") or ""
        if not header.lower().startswith("bearer "):
            return None
        token = header[7:].strip()

        if settings.api_token and safe_eq(token, settings.api_token):
            # Сервисный токен — это сам владелец сервера, а не «кто-то безымянный»:
            # иначе его записи нельзя было бы привязать к пользователю.
            with connect(settings.db_path) as conn:
                row = owner_row(conn)
            # Отключённого владельца токен не воскрешает: иначе `disabled_at`
            # обходился бы одним заголовком.
            if row is None or row["disabled_at"]:
                raise SubsonicError(40)
            return principal(row)

        # Не сервисный — значит токен нативного клиента.
        with connect(settings.db_path) as conn:
            who = session_principal(
                conn, token, kinds=(SESSION_KIND_WEB, SESSION_KIND_DEVICE)
            )
        if who is None:
            raise SubsonicError(40)
        return who

    def _from_credentials(request: Request) -> Principal:
        username = request.query_params.get("u")
        if not username:
            raise SubsonicError(10, "Required parameter is missing: u")

        limiter = _limiter(request)
        # Ключ — логин без учёта регистра плюс адрес: перебор одного аккаунта и
        # перебор логинов с одного адреса упираются в разные счётчики.
        user_key = f"u:{username.casefold()}"
        host_key = f"ip:{client_host(request)}"
        if limiter is not None and (limiter.left(user_key) <= 0 or limiter.left(host_key) <= 0):
            raise SubsonicError(40, TOO_MANY_ATTEMPTS)

        try:
            who = _authenticate(request, username)
        except SubsonicError as exc:
            # Считаем только неверные секреты. Код 50 («у пользователя нет
            # Subsonic-пароля») — не попытка подбора, и он не должен запирать.
            if limiter is not None and exc.code == 40:
                limiter.allow(user_key)
                limiter.allow(host_key)
            raise

        if limiter is not None:
            limiter.forget(user_key)
            limiter.forget(host_key)
        return who

    def _authenticate(request: Request, username: str) -> Principal:
        q = request.query_params
        password = q.get("p")
        token = q.get("t")
        salt = q.get("s")
        if not password and not (token and salt):
            raise SubsonicError(10, "Required parameter is missing: p or t+s")

        with connect(settings.db_path) as conn:
            row = user_by_username(conn, username)
            if row is None or row["disabled_at"]:
                # Отключённый отвечает как несуществующий: причину не раскрываем.
                raise SubsonicError(40)

            if password:
                if password.startswith("enc:"):
                    try:
                        password = bytes.fromhex(password[4:]).decode("utf-8")
                    except (ValueError, UnicodeDecodeError):
                        raise SubsonicError(40) from None
                if not _password_ok(row, password):
                    raise SubsonicError(40)
            else:
                # t = md5(пароль + соль): проверить можно только зная пароль.
                if not row["subsonic_password_enc"]:
                    raise SubsonicError(
                        50, "This user has no Subsonic password: sign in with p instead"
                    )
                try:
                    plain = decrypt_secret(
                        load_key(settings.secret_key),
                        row["subsonic_password_enc"],
                        row["key_version"],
                    )
                except SecretKeyError as exc:
                    # В лог — причина, но никогда не сам шифротекст.
                    logger.error("token auth failed for %s: %s", row["username"], exc)
                    raise SubsonicError(40) from None
                if not safe_eq(subsonic_token(plain, salt), token.lower()):
                    raise SubsonicError(40)

            conn.execute(
                "UPDATE users SET last_login_at = datetime('now') WHERE id = ? "
                "AND (last_login_at IS NULL "
                "     OR last_login_at < datetime('now', ?))",
                (row["id"], f"-{LAST_LOGIN_TOUCH_SECONDS} seconds"),
            )

        return principal(row)

    return require_auth


def current_user(request: Request) -> Principal:
    """Принципал текущего запроса. Зависимость уже отработала выше по стеку."""
    who = getattr(request.state, "principal", None)
    if not isinstance(who, Principal):
        # Сюда можно попасть только если роут подключили без require_auth.
        raise SubsonicError(40)
    return who


def method_name_from_path(path: str) -> str:
    """`/rest/ping.view` → `ping`."""
    name = path.rsplit("/", 1)[-1]
    if name.endswith(".view"):
        name = name[: -len(".view")]
    return name


__all__ = [
    "API_VERSION",
    "AUTH_COOKIE",
    "AUTH_QUERY",
    "AUTH_TOKEN",
    "ERROR_MESSAGES",
    "SERVER_VERSION",
    "SubsonicError",
    "TOO_MANY_ATTEMPTS",
    "current_user",
    "envelope",
    "error_response",
    "fail",
    "make_auth_dependency",
    "method_name_from_path",
    "ok",
    "safe_eq",
]
