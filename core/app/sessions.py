"""Веб-сессии: cookie вместо пароля в `localStorage`.

Пароль в браузере — это пароль, который уехал в чужой JS навсегда: любая XSS
читает `localStorage` один раз и пользуется им, даже когда дыру закрыли. Поэтому
веб ходит по сессионной cookie:

* токен — 32 случайных байта (`token_urlsafe`), в базе лежит только его sha256;
* cookie `HttpOnly` (JS не прочитает), `Secure` (не уедет по http), `SameSite=Lax`
  (сторонний сайт не заставит браузер приложить её к POST);
* отзыв — это `DELETE` строки в `sessions`, а не ожидание, пока истечёт.

`SameSite=Lax` пропускает cookie при переходе по ссылке с чужого сайта, поэтому
одной её мало: не-GET запросы из веба дополнительно требуют заголовок
`X-DMU-CSRF`. Сторонняя страница такой заголовок поставить не может — его нет
в списке CORS-safelisted, и браузер отправит preflight, которого мы не разрешаем.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from .users import Principal, principal

SESSION_COOKIE = "dmu_session"
SESSION_KIND_WEB = "web"
# Токен нативного клиента (Android/Windows): тот же `sessions`, другой вид.
# Приходит в `Authorization: Bearer`, живёт дольше веб-сессии: телефон в кармане
# не должен просить пароль каждые 30 дней.
SESSION_KIND_DEVICE = "device"
# Тридцать дней: телефон в кармане не должен просить пароль каждое утро,
# а украденную cookie всё же можно отозвать на сервере.
SESSION_TTL_SECONDS = 30 * 24 * 60 * 60
# Нативное приложение переустанавливают редко: полгода — разумный срок, всё
# равно отзывается удалением строки сессии.
DEVICE_TTL_SECONDS = 180 * 24 * 60 * 60
# Как часто обновляем `last_seen`. Каждый запрос — запись в SQLite, а их много.
LAST_SEEN_TOUCH_SECONDS = 300
TOKEN_BYTES = 32


def hash_token(token: str) -> str:
    """В базе — только хеш: дамп базы не даёт войти под чужим браузером."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    """SQLite хранит время строкой `YYYY-MM-DD HH:MM:SS` в UTC."""
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def create_session(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    kind: str = SESSION_KIND_WEB,
    user_agent: str | None = None,
    ttl_seconds: int = SESSION_TTL_SECONDS,
    now: datetime | None = None,
) -> str:
    """Заводит сессию и возвращает токен. Токен в базу не попадает — только хеш.

    `kind` отличает веб-cookie от токена нативного клиента: отзыв и проверка
    работают одинаково, но cookie-путь принимает только `web`.
    """
    token = secrets.token_urlsafe(TOKEN_BYTES)
    created = now or _now()
    conn.execute(
        "INSERT INTO sessions(id, user_id, kind, token_hash, created_at, last_seen, expires_at, "
        "user_agent) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
        (
            f"s_{secrets.token_hex(8)}",
            user_id,
            kind,
            hash_token(token),
            _stamp(created),
            _stamp(created),
            _stamp(created + timedelta(seconds=ttl_seconds)),
            (user_agent or "")[:255] or None,
        ),
    )
    return token


def session_principal(
    conn: sqlite3.Connection,
    token: str | None,
    *,
    kinds: tuple[str, ...] = (SESSION_KIND_WEB,),
) -> Principal | None:
    """Кто владелец токена. Просроченную и битую сессию убираем по ходу дела.

    `kinds` — какие виды сессий принимает вызывающий. Cookie-путь просит только
    `web`, а `Authorization: Bearer` — и веб, и токен устройства: отозванная
    сессия теряет доступ одинаково, откуда бы ни пришла.
    """
    if not token:
        return None

    marks = ",".join("?" for _ in kinds)
    row = conn.execute(
        "SELECT s.id AS session_id, s.expires_at, u.* FROM sessions s "
        "JOIN users u ON u.id = s.user_id "
        f"WHERE s.token_hash = ? AND s.kind IN ({marks})",
        (hash_token(token), *kinds),
    ).fetchone()
    if row is None:
        return None

    if row["expires_at"] is not None and row["expires_at"] < _stamp(_now()):
        conn.execute("DELETE FROM sessions WHERE id = ?", (row["session_id"],))
        return None
    if row["disabled_at"]:
        conn.execute("DELETE FROM sessions WHERE id = ?", (row["session_id"],))
        return None

    # Пульс визита — не чаще раза в LAST_SEEN_TOUCH_SECONDS.
    conn.execute(
        "UPDATE sessions SET last_seen = datetime('now') WHERE id = ? "
        "AND (last_seen IS NULL OR last_seen < datetime('now', ?))",
        (row["session_id"], f"-{LAST_SEEN_TOUCH_SECONDS} seconds"),
    )
    return Principal(user_id=row["id"], username=row["username"], role=row["role"])


def delete_session(conn: sqlite3.Connection, token: str | None) -> bool:
    """Выход: строку сессии удаляем, чтобы cookie бесполезна сразу."""
    if not token:
        return False
    cursor = conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
    return cursor.rowcount > 0


def purge_expired(conn: sqlite3.Connection) -> int:
    """Чистка просроченных сессий. Вызывается при входе, чтобы таблица не росла."""
    cursor = conn.execute(
        "DELETE FROM sessions WHERE expires_at IS NOT NULL AND expires_at < ?",
        (_stamp(_now()),),
    )
    return cursor.rowcount


__all__ = [
    "DEVICE_TTL_SECONDS",
    "LAST_SEEN_TOUCH_SECONDS",
    "SESSION_COOKIE",
    "SESSION_KIND_DEVICE",
    "SESSION_KIND_WEB",
    "SESSION_TTL_SECONDS",
    "create_session",
    "delete_session",
    "hash_token",
    "purge_expired",
    "session_principal",
]
