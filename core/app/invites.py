"""Инвайты: попасть в сервис можно по ссылке от владельца или, если владелец
включил `DMU_OPEN_REGISTRATION`, вообще без кода.

По умолчанию открытой регистрации нет (decisions.md, «Регистрация только по
инвайт-ссылке»): сервер раздаёт чужие библиотеки, и публичный портал — это первый
кандидат на блокировку и абьюз. Флаг снимается одной переменной окружения, когда
владелец сам решил, что ему проще пускать всех.

Код инвайта — это пароль на один раз. Поэтому:

* в базе лежит только `sha256(код)`: дамп базы не даёт никому войти;
* код генерируется `secrets.token_urlsafe(24)` — 192 бита, перебирать нечего;
* расход считается одним `UPDATE ... WHERE uses < max_uses` — два одновременных
  запроса не могут оба «пройти» проверку и оба создать пользователя.

Отдельно про сообщения об ошибках: недействительный, просроченный и уже
использованный код отвечают одинаково. Иначе форма регистрации превращается
в оракул «этот инвайт существует, попробуй его угадать».
"""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from .users import OWNER_ROLE, USER_ROLE

# Длина `token_urlsafe(24)` — 32 символа. Диапазон шире, чтобы старые/ручные
# коды не отвергались, но ничего кроме base64url не принимаем.
CODE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
# Логин: без кириллицы и пробелов. Причина прозаичная — Subsonic-клиенты и
# query string: логин уезжает в `u=` и должен переживать любой клиент.
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
# Сколько дней живёт ссылка по умолчанию: неделя. Ссылка ходит по мессенджерам,
# и вечная — это вечная дыра, если её переслали не туда.
DEFAULT_TTL_HOURS = 168
DEFAULT_MAX_USES = 1
MAX_MAX_USES = 1000

ROLE_USER = USER_ROLE
ROLE_OWNER = OWNER_ROLE
ALLOWED_ROLES = (ROLE_USER, ROLE_OWNER)


class InviteError(Exception):
    """Инвайт не годится. `code` — машинный код для клиента, не текст."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


# Одно сообщение на все случаи «ссылка не работает»: см. вступление модуля.
USELESS_CODE = "invite_invalid"
USELESS_MESSAGE = "Ссылка-приглашение недействительна: истекла, отозвана или уже использована"

USERNAME_MESSAGE = (
    "Логин не подошёл: 3–32 символа, только латинские буквы, цифры, «_» и «-», "
    "и он не должен быть занят"
)


def hash_code(code: str) -> str:
    return hashlib.sha256(code.strip().encode("utf-8")).hexdigest()


def new_code() -> str:
    return secrets.token_urlsafe(24)


def invite_url(code: str, base_url: str) -> str:
    return f"{base_url.rstrip('/')}/invite/{code}"


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def create_invite(
    conn: sqlite3.Connection,
    created_by: str,
    *,
    role: str = ROLE_USER,
    max_uses: int = DEFAULT_MAX_USES,
    ttl_hours: int | None = DEFAULT_TTL_HOURS,
    now: datetime | None = None,
) -> tuple[str, str]:
    """Создаёт инвайт и возвращает `(id, код)`. Код показывается ровно один раз."""
    if role not in ALLOWED_ROLES:
        raise ValueError(f"роль {role!r} не поддерживается: только {ALLOWED_ROLES}")
    if max_uses < 1 or max_uses > MAX_MAX_USES:
        raise ValueError(f"max_uses должен быть 1..{MAX_MAX_USES}")

    created = now or datetime.now(timezone.utc)
    expires_at = _stamp(created + timedelta(hours=ttl_hours)) if ttl_hours else None

    # Коллизия хеша практически невозможна, но UNIQUE сделал бы её тихой
    # ошибкой регистрации — поэтому пробуем ещё раз с новым кодом.
    for _ in range(3):
        code = new_code()
        invite_id = f"inv_{secrets.token_hex(8)}"
        try:
            conn.execute(
                "INSERT INTO invites(id, code_hash, created_by, role, max_uses, uses, expires_at, "
                "created_at) VALUES(?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    invite_id,
                    hash_code(code),
                    created_by,
                    role,
                    max_uses,
                    expires_at,
                    _stamp(created),
                ),
            )
        except sqlite3.IntegrityError:
            continue
        return invite_id, code

    raise InviteError(USELESS_CODE, "Не удалось создать инвайт, попробуй ещё раз")


def find_invite(conn: sqlite3.Connection, code: str) -> sqlite3.Row | None:
    """Ищет по хешу. Ничего не говорит о том, годен ли инвайт."""
    text = (code or "").strip()
    if not CODE_PATTERN.match(text):
        return None
    return conn.execute(
        "SELECT * FROM invites WHERE code_hash = ?", (hash_code(text),)
    ).fetchone()


def invite_usable(row: sqlite3.Row | None, now: datetime | None = None) -> bool:
    """Проверка «ссылка ещё работает» без изменения счётчика."""
    if row is None:
        return False
    if row["revoked_at"]:
        return False
    if row["uses"] >= row["max_uses"]:
        return False
    if row["expires_at"] is not None and row["expires_at"] < _stamp(now or datetime.now(timezone.utc)):
        return False
    return True


def consume_invite(conn: sqlite3.Connection, invite_id: str, now: datetime | None = None) -> bool:
    """Атомарно тратит одно использование.

    Проверка и увеличение — один `UPDATE`: между «прочитал uses» и «записал
    uses+1» вклинился бы второй запрос, и одноразовая ссылка сработала бы дважды.
    `False` — инвайт уже не годится; откатывать нечего.
    """
    cursor = conn.execute(
        "UPDATE invites SET uses = uses + 1 "
        "WHERE id = ? AND revoked_at IS NULL AND uses < max_uses "
        "AND (expires_at IS NULL OR expires_at >= ?)",
        (invite_id, _stamp(now or datetime.now(timezone.utc))),
    )
    return cursor.rowcount > 0


def revoke_invite(conn: sqlite3.Connection, invite_id: str) -> bool:
    """Отзыв: ссылка перестаёт работать, даже если использования остались."""
    cursor = conn.execute(
        "UPDATE invites SET revoked_at = datetime('now') WHERE id = ? AND revoked_at IS NULL",
        (invite_id,),
    )
    return cursor.rowcount > 0


__all__ = [
    "ALLOWED_ROLES",
    "CODE_PATTERN",
    "DEFAULT_MAX_USES",
    "DEFAULT_TTL_HOURS",
    "InviteError",
    "MAX_MAX_USES",
    "ROLE_OWNER",
    "ROLE_USER",
    "USERNAME_MESSAGE",
    "USERNAME_PATTERN",
    "USELESS_CODE",
    "USELESS_MESSAGE",
    "consume_invite",
    "create_invite",
    "find_invite",
    "hash_code",
    "invite_url",
    "invite_usable",
    "new_code",
    "revoke_invite",
]
