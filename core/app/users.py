"""Пользователи: кто ходит в сервис и чьи это лайки, история и устройства.

Одна строка `users` = один человек. Роль `owner` — владелец сервера: он один
может управлять сервисом и видеть всё; `user` — обычный
участник, у которого из общего только каталог.

Аутентификация живёт в `subsonic.py` (там код ошибок Subsonic), а здесь — данные
пользователя и всё, что связано с его секретами.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
from dataclasses import dataclass

from .config import Settings
from .db import connect
from .security import (
    KEY_VERSION,
    encrypt_secret,
    hash_password,
    load_key,
)

logger = logging.getLogger("dmu.core.users")

OWNER_ROLE = "owner"
USER_ROLE = "user"
# Владелец один и появляется при первом запуске. Фиксированный id нужен, чтобы
# миграция v3→v4 могла привязать старые лайки ещё до bootstrap.
OWNER_ID = "u_owner"
USER_ID_PREFIX = "u_"

# `changeme` — значение из документации и `.env.example`, его знает любой, кто
# открыл README. Пустой пароль ещё хуже. Владельца с таким паролем не заводим.
PLACEHOLDER_PASSWORDS = frozenset({"", "changeme"})
# Команда генерации — та же, что для DMU_SECRET_KEY: одна привычка на все секреты.
PASSWORD_HELP = (
    'Сгенерируй пароль: python -c "import secrets;print(secrets.token_hex(32))" '
    "и положи его в DMU_PASSWORD в окружении сервиса."
)


@dataclass(frozen=True)
class Principal:
    """Кто именно делает запрос. Дальше по коду — только он, без `DMU_USER`."""

    user_id: str
    username: str
    role: str

    @property
    def is_owner(self) -> bool:
        return self.role == OWNER_ROLE


def principal(row: sqlite3.Row) -> Principal:
    return Principal(user_id=row["id"], username=row["username"], role=row["role"])


def user_by_username(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    """Ищет по логину без учёта регистра: колонка объявлена COLLATE NOCASE."""
    return conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()


def owner_row(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM users WHERE role = ? ORDER BY created_at LIMIT 1", (OWNER_ROLE,)
    ).fetchone()


def create_user(
    conn: sqlite3.Connection,
    key: bytes,
    username: str,
    password: str,
    *,
    role: str = USER_ROLE,
    display_name: str | None = None,
    user_id: str | None = None,
) -> Principal:
    """Заводит пользователя с обоими секретами: scrypt-хешем и шифром Subsonic."""
    username = (username or "").strip()
    if not username:
        raise ValueError("логин не может быть пустым")
    if not password:
        raise ValueError("пароль не может быть пустым")

    user_id = user_id or USER_ID_PREFIX + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO users(id, username, display_name, role, password_hash, "
        "subsonic_password_enc, key_version) VALUES(?, ?, ?, ?, ?, ?, ?)",
        (
            user_id,
            username,
            display_name or username,
            role,
            hash_password(password),
            encrypt_secret(key, password),
            KEY_VERSION,
        ),
    )
    return Principal(user_id=user_id, username=username, role=role)


def set_password(conn: sqlite3.Connection, key: bytes, user_id: str, password: str) -> None:
    """Меняет пароль: и хеш для веба, и шифр для Subsonic-клиентов.

    Заодно рвёт живые сессии: пароль меняют в том числе тогда, когда он мог
    утечь, и оставлять после этого рабочими старые cookie — значит не поменять
    ничего. Смена пароля обязана выкидывать всех, кто вошёл со старым.

    Молча «ничего не обновить» нельзя: опечатка в id пользователя выглядела бы
    как успешная смена пароля, а вход остался бы старым.
    """
    if not password:
        raise ValueError("пароль не может быть пустым")
    cursor = conn.execute(
        "UPDATE users SET password_hash = ?, subsonic_password_enc = ?, key_version = ? "
        "WHERE id = ?",
        (hash_password(password), encrypt_secret(key, password), KEY_VERSION, user_id),
    )
    if cursor.rowcount == 0:
        raise ValueError(f"пользователь {user_id!r} не найден: пароль не изменён")
    close_sessions(conn, user_id)


def close_sessions(conn: sqlite3.Connection, user_id: str) -> int:
    return conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,)).rowcount


def set_disabled(conn: sqlite3.Connection, user_id: str, disabled: bool) -> int:
    """Блокировка и отзыв всех веб- и мобильных сессий в одной транзакции."""
    changed = conn.execute(
        "UPDATE users SET disabled_at = CASE WHEN ? THEN datetime('now') ELSE NULL END "
        "WHERE id = ? AND role = ?", (disabled, user_id, USER_ROLE)
    )
    if not changed.rowcount:
        raise ValueError("Можно менять доступ только существующего слушателя")
    return close_sessions(conn, user_id) if disabled else 0


def check_initial_password(settings: Settings) -> None:
    """Не даёт завести владельца с паролем из документации.

    Проверяем только момент, когда пароль из окружения реально становится
    паролем владельца. Если владелец уже есть, `DMU_PASSWORD` не используется,
    и его значение ни на что не влияет.
    """
    password = (settings.password or "").strip()
    if password.lower() not in PLACEHOLDER_PASSWORDS:
        return
    shown = "пустой" if not password else repr(password)
    raise RuntimeError(
        f"DMU_PASSWORD {shown}: владельца с паролем из документации не создаём — "
        "его подберут первым же запросом. "
        f"{PASSWORD_HELP} Задать пароль потом вручную: "
        f"python -m app.tools.passwd --user {settings.user}"
    )


def bootstrap_user(settings: Settings) -> None:
    """Первый запуск и переход со старой схемы: владелец из `DMU_USER`/`DMU_PASSWORD`.

    Пароль из окружения используется ровно один раз — пока в базе нет владельца
    с настоящими секретами. Дальше он игнорируется (с одним предупреждением):
    иначе смена `DMU_PASSWORD` на сервере молча переписала бы пароль живого
    пользователя.
    """
    with connect(settings.db_path) as conn:
        rows = conn.execute(
            "SELECT id, username, password_hash FROM users ORDER BY created_at"
        ).fetchall()

        if rows and not settings.secret_key:
            # Ключ нужен не «на будущее»: без него Subsonic-пароли не расшифровать,
            # и все клиенты молча получат код 40. Лучше не подняться вовсе.
            raise RuntimeError(
                f"В базе {len(rows)} пользовател(ь/ей), но DMU_SECRET_KEY не задан: "
                "пароли Subsonic-клиентов расшифровать нечем, вход по t+s работать не будет. "
                "Задай ключ в окружении сервиса (см. .env.example) и перезапусти."
            )

        key = load_key(settings.secret_key)

        if not rows:
            check_initial_password(settings)
            create_user(
                conn,
                key,
                settings.user,
                settings.password,
                role=OWNER_ROLE,
                user_id=OWNER_ID,
            )
            logger.warning(
                "База пуста: создан владелец %r из DMU_USER/DMU_PASSWORD", settings.user
            )
            return

        # Миграция v3→v4 заводит строку владельца без секретов: привязать старые
        # лайки к кому-то надо, а пароля в базе ещё нет.
        shells = [row for row in rows if row["password_hash"] is None]
        if len(rows) == 1 and shells:
            check_initial_password(settings)
            user_id = rows[0]["id"]
            conn.execute(
                "UPDATE users SET username = ?, display_name = ?, role = ? WHERE id = ?",
                (settings.user, settings.user, OWNER_ROLE, user_id),
            )
            set_password(conn, key, user_id, settings.password)
            logger.warning(
                "Владелец из миграции: логин и пароль взяты из DMU_USER/DMU_PASSWORD (%r)",
                settings.user,
            )
            return

        logger.warning(
            "Пользователи уже есть (%d): DMU_USER/DMU_PASSWORD не используются. "
            "Пароль меняется через set_password, а не через окружение",
            len(rows),
        )


__all__ = [
    "OWNER_ID",
    "OWNER_ROLE",
    "PLACEHOLDER_PASSWORDS",
    "PASSWORD_HELP",
    "USER_ROLE",
    "Principal",
    "bootstrap_user",
    "check_initial_password",
    "create_user",
    "owner_row",
    "principal",
    "set_password",
    "user_by_username",
]
