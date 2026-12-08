"""Вход в веб, выход и регистрация по инвайту.

Отдельный модуль, потому что эти три роута — единственные в `/api`, которые
доступны без авторизации (иначе войти было бы нечем). Всё остальное закрыто
общей зависимостью в `main.create_app`.

Ответы остаются в формате Subsonic-конверта: веб разбирает `/api` одним кодом,
и второй диалект ошибок означал бы вторую ветку разбора в клиенте. Единственное
исключение — CSRF: там нужен настоящий HTTP 403, иначе защита выглядит как успех.

Пароль в теле ответа не появляется нигде: при успешном входе браузер получает
только `Set-Cookie`, а токен сессии в JSON не дублируется — иначе он окажется
в логах прокси и в истории запросов ровно так же, как пароль.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
from functools import lru_cache

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..csrf import CsrfError, check_origin, csrf_ok, needs_csrf
from ..db import connect
from ..invites import (
    USERNAME_MESSAGE,
    USERNAME_PATTERN,
    USELESS_MESSAGE,
    consume_invite,
    find_invite,
    invite_usable,
)
from ..limits import client_host
from ..security import SecretKeyError, hash_password, load_key, verify_password
from ..sessions import (
    DEVICE_TTL_SECONDS,
    SESSION_COOKIE,
    SESSION_KIND_DEVICE,
    SESSION_TTL_SECONDS,
    create_session,
    delete_session,
    purge_expired,
)
from ..subsonic import SubsonicError, ok
from ..users import PLACEHOLDER_PASSWORDS, create_user, user_by_username

logger = logging.getLogger("dmu.core.auth_routes")

router = APIRouter()

# Пароль уезжает в query string Subsonic-клиентов, поэтому 8 символов — тот же
# порог, что у CLI `app.tools.passwd`.
MIN_PASSWORD_LENGTH = 8
PASSWORD_MESSAGE = (
    f"Пароль не подошёл: нужно минимум {MIN_PASSWORD_LENGTH} символов и не «changeme»"
)

# Ошибки входа: одинаковый код и текст на «нет такого», «неверный пароль» и
# «отключён». Причину по телу ответа не узнать.
LOGIN_FAILED = "Неверный логин или пароль"


class LoginRequest(BaseModel):
    username: str
    password: str


class RegisterRequest(BaseModel):
    code: str
    username: str
    password: str


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    """Хеш случайного пароля: неизвестному логину scrypt тоже считаем.

    Иначе «нет такой учётки» отвечает в разы быстрее, чем «неверный пароль»,
    и логины перебираются по времени ответа.
    """
    return hash_password(secrets.token_hex(16))


def _with_cookie(payload: dict, token: str) -> JSONResponse:
    """Успешный ответ плюс cookie. Токен есть только в `Set-Cookie`."""
    response = ok(payload)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL_SECONDS,
        # HttpOnly: JS не прочитает. Secure: по http не уедет.
        # Lax: сторонний сайт не приложит cookie к POST.
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    return response


@router.post("/auth/login")
def login(request: Request, body: LoginRequest) -> object:
    # Cookie ещё нет, CSRF-заголовок требовать не с чего: форму с чужого сайта
    # ловим по `Origin`/`Referer`. Клиенты без заголовка (curl, мобильный) проходят.
    check_origin(request, request.app.state.settings.public_url)

    username = (body.username or "").strip()
    password = body.password or ""
    if not username or not password:
        raise SubsonicError(10, "Нужны логин и пароль")

    # Ключ — логин без учёта регистра: перебор одного аккаунта не должен
    # упираться только в scrypt, он должен упираться в отказ.
    limiter = request.app.state.login_limiter
    attempt_key = username.casefold()
    if not limiter.allow(attempt_key):
        raise SubsonicError(50, "Слишком много попыток входа, попробуй позже")

    with connect(request.app.state.settings.db_path) as conn:
        purge_expired(conn)
        row = user_by_username(conn, username)
        stored = row["password_hash"] if row is not None else _dummy_hash()
        matched = verify_password(password, stored)
        if row is None or row["disabled_at"] or not matched:
            raise SubsonicError(40, LOGIN_FAILED)

        limiter.forget(attempt_key)
        token = create_session(conn, row["id"], user_agent=request.headers.get("user-agent"))

    logger.info("вход в веб: %r", row["username"])
    return _with_cookie({"user": {"username": row["username"], "role": row["role"]}}, token)


@router.post("/auth/token")
def device_token(request: Request, body: LoginRequest) -> object:
    """Вход нативного клиента: device-токен в JSON вместо cookie.

    Вебу токен в JSON не дублируется — он утёк бы в логи прокси, как пароль.
    Но клиенту Android/Windows cookie неудобен: он носит `Authorization: Bearer`
    и хранит токен в защищённом хранилище. Здесь токен — цель запроса, а не
    побочный эффект; отзывается он удалением строки `sessions`, как cookie.
    """
    check_origin(request, request.app.state.settings.public_url)

    username = (body.username or "").strip()
    password = body.password or ""
    if not username or not password:
        raise SubsonicError(10, "Нужны логин и пароль")

    # Тот же счётчик, что у входа в веб: перебор одного аккаунта не должен
    # обходить лимит сменой двери.
    limiter = request.app.state.login_limiter
    attempt_key = username.casefold()
    if not limiter.allow(attempt_key):
        raise SubsonicError(50, "Слишком много попыток входа, попробуй позже")

    with connect(request.app.state.settings.db_path) as conn:
        purge_expired(conn)
        row = user_by_username(conn, username)
        stored = row["password_hash"] if row is not None else _dummy_hash()
        matched = verify_password(password, stored)
        if row is None or row["disabled_at"] or not matched:
            raise SubsonicError(40, LOGIN_FAILED)

        limiter.forget(attempt_key)
        session_token = create_session(
            conn,
            row["id"],
            kind=SESSION_KIND_DEVICE,
            ttl_seconds=DEVICE_TTL_SECONDS,
            user_agent=request.headers.get("user-agent"),
        )

    logger.info("вход с устройства: %r", row["username"])
    return ok(
        {
            "token": session_token,
            "user": {"username": row["username"], "role": row["role"]},
        }
    )


@router.post("/auth/logout")
def logout(request: Request) -> object:
    """Удаляет сессию на сервере и чистит cookie.

    Роут без общей зависимости авторизации: выйти можно и «из ниоткуда». Но если
    сессия есть, не-GET обязан нести CSRF-заголовок — иначе чужой сайт разлогинит
    человека одной формой.
    """
    token = request.cookies.get(SESSION_COOKIE)
    if token and needs_csrf(request) and not csrf_ok(request):
        raise CsrfError()

    with connect(request.app.state.settings.db_path) as conn:
        removed = delete_session(conn, token)

    response = ok({"logged_out": removed})
    # Без `httponly`/`secure` при удалении: браузеру важен только срок жизни.
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.post("/auth/register")
def register(request: Request, body: RegisterRequest) -> object:
    """Регистрация по инвайту: код — одноразовый пароль, логин выбирает человек.

    Порядок важен: сначала дешёвая проверка ввода, потом атомарный расход
    инвайта, потом создание пользователя. Если создание упало, исключение
    выходит из `with connect(...)` — транзакция откатывается вместе с расходом,
    и человек не теряет ссылку зря.
    """
    settings = request.app.state.settings
    # Регистрация — тот же не-GET без cookie: чужой сайт не должен уметь
    # израсходовать инвайт или создать учётку от имени человека.
    check_origin(request, settings.public_url)

    username = (body.username or "").strip()
    password = body.password or ""

    # Потолок на попытки регистрации: иначе один клиент устраивает перебор
    # кодов (и заодно бесконечные транзакции записи) на 1 vCPU. Ключ — адрес
    # клиента; за прокси он берётся из `X-Forwarded-For`, иначе все запросы
    # с VPS выглядели бы одним человеком (см. `limits.client_host`).
    if not request.app.state.register_limiter.allow(client_host(request)):
        raise SubsonicError(50, "Слишком много попыток регистрации, попробуй позже")

    if not USERNAME_PATTERN.match(username):
        # Тот же текст, что и для занятого логина: иначе форма регистрации
        # превращается в проверялку «есть ли тут такой пользователь».
        raise SubsonicError(10, USERNAME_MESSAGE)
    if len(password) < MIN_PASSWORD_LENGTH or password.strip().lower() in PLACEHOLDER_PASSWORDS:
        raise SubsonicError(10, PASSWORD_MESSAGE)

    try:
        key = load_key(settings.secret_key)
    except SecretKeyError:
        # В лог — только факт: ключа нет, второй секрет создать нечем.
        logger.error("регистрация невозможна: DMU_SECRET_KEY не задан или испорчен")
        raise SubsonicError(0, "Сервер не готов принимать регистрации, обратись к владельцу") from None

    with connect(settings.db_path) as conn:
        code_value = (body.code or "").strip()
        invite = None
        if code_value:
            invite = find_invite(conn, code_value)
            if not invite_usable(invite):
                # Истёкший, отозванный, использованный и неверный код — один ответ.
                raise SubsonicError(10, USELESS_MESSAGE)

            if not consume_invite(conn, invite["id"]):
                # Между проверкой и расходом инвайт успели забрать или отозвать.
                raise SubsonicError(10, USELESS_MESSAGE)
        elif not settings.open_registration:
            # Пустой код, а сервер закрыт: отдельный код ошибки (20), иначе клиент
            # не отличит «нужен пригласительный код» от «логин занят» и не покажет
            # поле кода. Пригласительный код остаётся рабочей дверью.
            raise SubsonicError(
                20,
                "Свободной регистрации нет: нужен код приглашения",
            )

        if user_by_username(conn, username) is not None:
            raise SubsonicError(10, USERNAME_MESSAGE)

        try:
            who = create_user(conn, key, username, password, role=invite["role"] if invite else "user")
        except sqlite3.IntegrityError:
            # Уникальность логина держит база: две одновременные регистрации
            # не должны превращаться в 500.
            raise SubsonicError(10, USERNAME_MESSAGE) from None

    logger.info(
        "зарегистрирован пользователь %r (%s)",
        who.username,
        f"по инвайту {invite['id']}" if invite else "открытая регистрация",
    )
    return ok({"user": {"username": who.username, "role": who.role}})
