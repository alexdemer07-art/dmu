"""Пользователи DMU: кто есть, кто живой, добавить/сменить пароль/отключить.

Запуск на сервере из каталога `/home/demer/dmu`:

    .venv/bin/python -m app.scripts_users list
    .venv/bin/python -m app.scripts_users add dasha
    .venv/bin/python -m app.scripts_users passwd dasha
    .venv/bin/python -m app.scripts_users disable dasha
    .venv/bin/python -m app.scripts_users kick dasha
    .venv/bin/python -m app.scripts_users remove dasha
    .venv/bin/python -m app.scripts_users invite --url https://music.demerdxbx.ru

Почему отдельный CLI, а не кнопки в вебе: добавление учётки — редкое действие
с последствиями (человек получает доступ к серверу и каталогу), и делать его
из интерфейса, который сам же требует этой учётки, — лишняя дверь. Смотрим
«кто живой» тем же инструментом, без веба.

Пароли: если не передать `--password`, скрипт генерирует длинный и печатает
его один раз. Пароль пишется и в scrypt-хеш (веб), и в обратимый шифр
(Subsonic-клиенты) — через те же функции, что у приложения, иначе вход
разойдётся с тем, чем ходит телефон.
"""

from __future__ import annotations

import argparse
import datetime as dt
import secrets
import sqlite3
import string
import sys
from pathlib import Path

from . import invites, users
from .config import load_settings
from .db import connect
from .security import load_key

# Сколько дней считаем «недавней активностью» по умолчанию.
RECENT_DAYS = 30


def _password(value: str | None) -> str:
    """Пароль из аргумента или сгенерированный: 20 символов без похожих друг на друга."""
    if value:
        return value
    alphabet = string.ascii_letters + string.digits + "-_"
    return "".join(secrets.choice(alphabet) for _ in range(20))


def _stats(conn: sqlite3.Connection, user_id: str) -> dict:
    """Что человек делал: прослушивания, лайки, последний вход, живые сессии."""
    row = conn.execute(
        """
        SELECT
            (SELECT COUNT(*) FROM plays WHERE user_id = ?) AS plays_all,
            (SELECT COUNT(*) FROM plays
              WHERE user_id = ? AND played_at >= datetime('now', ?)) AS plays_recent,
            (SELECT MAX(played_at) FROM plays WHERE user_id = ?) AS last_play,
            (SELECT COUNT(*) FROM likes WHERE user_id = ?) AS likes,
            (SELECT COUNT(*) FROM playlists WHERE user_id = ?) AS playlists,
            (SELECT COUNT(*) FROM sessions
              WHERE user_id = ? AND expires_at > datetime('now')) AS sessions
        """,
        (user_id, user_id, f"-{RECENT_DAYS} days", user_id, user_id, user_id, user_id),
    ).fetchone()
    return dict(row)


def _fmt_ago(value: str | None) -> str:
    """Человеческое «когда»: сегодня / N дней назад / дата."""
    if not value:
        return "—"
    try:
        moment = dt.datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value[:10]
    days = (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - moment).days
    if days <= 0:
        return "сегодня"
    if days == 1:
        return "вчера"
    if days < 60:
        return f"{days} дн. назад"
    return value[:10]


def cmd_list(args) -> int:
    settings = load_settings()
    with connect(settings.db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM users ORDER BY created_at"
        ).fetchall()
        if not rows:
            print("пользователей нет")
            return 0
        width = max(len(row["username"]) for row in rows)
        recent = f"за {RECENT_DAYS} дн."
        header = (
            f"{'логин':<{width}}  {'роль':<5}  {'вход':<12}  {'слушал':<12}  "
            f"{'треков':>7}  {recent:>9}  {'лайков':>6}"
        )
        print(header)
        print("-" * len(header))
        for row in rows:
            stats = _stats(conn, row["id"])
            state = " (отключён)" if row["disabled_at"] else ""
            print(
                f"{row['username']:<{width}}  {row['role']:<5}  "
                f"{_fmt_ago(row['last_login_at']):<12}  {_fmt_ago(stats['last_play']):<12}  "
                f"{stats['plays_all']:>7}  {stats['plays_recent']:>9}  {stats['likes']:>6}{state}"
            )
        print()
        print("слушал — последнее прослушивание, треков — всего за всё время,")
        print(f"за {RECENT_DAYS} дн. — активность за окно, лайков — сколько любимых.")
    return 0


def _by_name(conn: sqlite3.Connection, username: str) -> sqlite3.Row:
    row = users.user_by_username(conn, username)
    if row is None:
        raise SystemExit(f"нет такого пользователя: {username}")
    return row


def cmd_add(args) -> int:
    settings = load_settings()
    key = load_key(settings.secret_key)
    password = _password(args.password)
    with connect(settings.db_path) as conn:
        if users.user_by_username(conn, args.username) is not None:
            raise SystemExit(f"пользователь {args.username} уже есть")
        principal = users.create_user(conn, key, args.username, password, role="user")
    print(f"создан {principal.username} ({principal.user_id})")
    if not args.password:
        print(f"пароль: {password}")
        print("сохрани его: второй раз показать не сможем, только сменить.")
    return 0


def cmd_passwd(args) -> int:
    settings = load_settings()
    key = load_key(settings.secret_key)
    password = _password(args.password)
    with connect(settings.db_path) as conn:
        row = _by_name(conn, args.username)
        users.set_password(conn, key, row["id"], password)
    print(f"пароль {args.username} обновлён")
    if not args.password:
        print(f"новый пароль: {password}")
    return 0


def cmd_invite(args) -> int:
    """Выдаёт ссылку-приглашение: человек сам выбирает логин и пароль.

    Это замена «завести учётку руками»: владелец не придумывает пароль и не
    пересылает его в мессенджере — одноразовый код живёт ограниченное время,
    а в базе лежит только его хеш.

    `--shared` — «общая» ссылка: много использований и без срока. Такая ссылка
    равносильна сайту с открытой регистрацией, поэтому её надо уметь отозвать
    (`invites` + `revoke`).
    """
    settings = load_settings()
    role = args.role
    uses = invites.MAX_MAX_USES if args.shared else args.uses
    ttl_hours = None if args.shared or args.days == 0 else args.days * 24
    try:
        with connect(settings.db_path) as conn:
            # `created_by` ссылается на `users.id`, а не на логин: разбираем
            # и логин, и id, иначе INSERT падает по внешнему ключу.
            who = (args.by or settings.user).strip()
            row = users.user_by_username(conn, who) or conn.execute(
                "SELECT id FROM users WHERE id = ?", (who,)
            ).fetchone()
            if row is None:
                raise SystemExit(f"нет такого пользователя для --by: {who}")
            invite_id, code = invites.create_invite(
                conn,
                created_by=row["id"],
                role=role,
                max_uses=uses,
                ttl_hours=ttl_hours,
            )
    except ValueError as exc:
        raise SystemExit(str(exc)) from None

    base = (args.url or getattr(settings, "public_url", "") or "").rstrip("/")
    kind = "общая" if args.shared else "одноразовая"
    print(f"инвайт {invite_id}: {kind}, роль {role}, использований до {uses}"
          + (" , без срока" if ttl_hours is None else f", {ttl_hours // 24} дн."))
    if base:
        print(f"ссылка: {invites.invite_url(code, base)}")
    print(f"код: {code}")
    print("код показывается один раз: в базе только хеш. Отозвать — `invites` и `revoke`.")
    return 0


def cmd_invites(args) -> int:
    """Список выданных ссылок: чем делились, сколько раз сработало, живая ли."""
    settings = load_settings()
    with connect(settings.db_path) as conn:
        rows = conn.execute(
            "SELECT id, role, uses, max_uses, expires_at, revoked_at, created_at "
            "FROM invites ORDER BY created_at DESC LIMIT 50"
        ).fetchall()

    if not rows:
        print("инвайтов нет")
        return 0

    print(f"{'id':<20} {'роль':<6} {'исп.':>9}  {'до':<20} {'статус'}")
    for row in rows:
        status = "отозван" if row["revoked_at"] else "живой"
        print(
            f"{row['id']:<20} {row['role']:<6} "
            f"{str(row['uses']) + '/' + str(row['max_uses']):>9}  "
            f"{(row['expires_at'] or 'без срока'):<20} {status}"
        )
    return 0


def cmd_revoke(args) -> int:
    """Отзыв ссылки: перестаёт работать сразу, даже если использования остались."""
    settings = load_settings()
    with connect(settings.db_path) as conn:
        ok = invites.revoke_invite(conn, args.invite_id)
    if not ok:
        raise SystemExit(f"нечего отзывать: {args.invite_id} нет или уже отозван")
    print(f"инвайт {args.invite_id} отозван")
    return 0


def cmd_kick(args) -> int:
    """Выкидывает все живые сессии человека, не меняя пароль.

    Нужно, когда устройство потерялось: `passwd` тоже рвёт сессии, но менять
    пароль на телефоне в этот момент — лишняя работа, а доступа быть не должно.
    """
    settings = load_settings()
    with connect(settings.db_path) as conn:
        row = _by_name(conn, args.username)
        removed = conn.execute(
            "DELETE FROM sessions WHERE user_id = ?", (row["id"],)
        ).rowcount
    print(f"{args.username}: закрыто сессий {removed}")
    return 0


def cmd_disable(args) -> int:
    settings = load_settings()
    with connect(settings.db_path) as conn:
        row = _by_name(conn, args.username)
        if row["role"] == "owner":
            raise SystemExit("владельца отключить нельзя: останешься без входа")
        conn.execute(
            "UPDATE users SET disabled_at = datetime('now') WHERE id = ?", (row["id"],)
        )
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
    print(f"{args.username} отключён, сессии сброшены")
    return 0


def cmd_enable(args) -> int:
    settings = load_settings()
    with connect(settings.db_path) as conn:
        row = _by_name(conn, args.username)
        conn.execute("UPDATE users SET disabled_at = NULL WHERE id = ?", (row["id"],))
    print(f"{args.username} снова может входить")
    return 0


def cmd_remove(args) -> int:
    settings = load_settings()
    with connect(settings.db_path) as conn:
        row = _by_name(conn, args.username)
        if row["role"] == "owner":
            raise SystemExit("владельца удалить нельзя")
        stats = _stats(conn, row["id"])
        if not args.yes:
            answer = input(
                f"Удалить {args.username}? Вместе с ним уйдут {stats['plays_all']} "
                f"прослушиваний, {stats['likes']} лайков и плейлисты. [y/N] "
            )
            if answer.strip().lower() not in {"y", "yes", "д", "да"}:
                print("отменено")
                return 1
        conn.execute("DELETE FROM users WHERE id = ?", (row["id"],))
    print(f"{args.username} удалён")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Пользователи DMU")
    sub = parser.add_subparsers(dest="command")

    p_list = sub.add_parser("list", help="кто есть и кто живой")
    p_list.set_defaults(func=cmd_list)

    p_add = sub.add_parser("add", help="завести учётку")
    p_add.add_argument("username")
    p_add.add_argument("--password", default=None, help="не задан — сгенерируем")
    p_add.set_defaults(func=cmd_add)

    p_pass = sub.add_parser("passwd", help="сменить пароль")
    p_pass.add_argument("username")
    p_pass.add_argument("--password", default=None, help="не задан — сгенерируем")
    p_pass.set_defaults(func=cmd_passwd)

    p_kick = sub.add_parser("kick", help="выкинуть все сессии человека")
    p_kick.add_argument("username")
    p_kick.set_defaults(func=cmd_kick)

    p_invite = sub.add_parser("invite", help="выдать ссылку-приглашение на регистрацию")
    p_invite.add_argument("--role", default=invites.ROLE_USER, choices=invites.ALLOWED_ROLES)
    p_invite.add_argument("--uses", type=int, default=invites.DEFAULT_MAX_USES)
    p_invite.add_argument("--days", type=int, default=invites.DEFAULT_TTL_HOURS // 24, help="0 — без срока")
    p_invite.add_argument("--shared", action="store_true", help="общая ссылка: до 1000 регистраций и без срока")
    p_invite.add_argument("--by", default=None, help="логин или id того, кто выдал (по умолчанию владелец из настроек)")
    p_invite.add_argument("--url", default=None, help="адрес сервера для ссылки (по умолчанию из настроек)")
    p_invite.set_defaults(func=cmd_invite)

    p_invites = sub.add_parser("invites", help="список выданных ссылок")
    p_invites.set_defaults(func=cmd_invites)

    p_revoke = sub.add_parser("revoke", help="отозвать ссылку")
    p_revoke.add_argument("invite_id")
    p_revoke.set_defaults(func=cmd_revoke)

    p_dis = sub.add_parser("disable", help="закрыть вход и сбросить сессии")
    p_dis.add_argument("username")
    p_dis.set_defaults(func=cmd_disable)

    p_en = sub.add_parser("enable", help="вернуть вход")
    p_en.add_argument("username")
    p_en.set_defaults(func=cmd_enable)

    p_rm = sub.add_parser("remove", help="удалить вместе с данными")
    p_rm.add_argument("username")
    p_rm.add_argument("--yes", action="store_true", help="без вопроса")
    p_rm.set_defaults(func=cmd_remove)

    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
