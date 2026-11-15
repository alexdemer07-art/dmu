"""Смена пароля пользователя из командной строки.

Запуск из каталога `core/` (там, где лежит `app/`):

    python -m app.tools.passwd --user demer

Пароль читается через `getpass`: он не попадает ни в вывод, ни в историю шелла,
ни в командную строку (её видно в `ps` соседям по серверу). Меняются оба секрета —
scrypt-хеш для веба и AES-GCM шифр для Subsonic, — поэтому клиенты продолжают
входить и по `p`, и по `t`+`s`.

База и ключ берутся из того же окружения, что у сервиса (`DMU_DB_PATH`,
`DMU_SECRET_KEY`), либо база указывается явно через `--db`.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from dataclasses import replace
from pathlib import Path

from ..config import Settings, load_settings
from ..db import connect
from ..security import SecretKeyError, load_key
from ..users import PLACEHOLDER_PASSWORDS, set_password, user_by_username

# Короче — уже перебор с одного ноутбука. Пароль ходит в query string Subsonic,
# поэтому экономить на длине здесь особенно не за что.
MIN_PASSWORD_LENGTH = 8

PROG = "python -m app.tools.passwd"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Меняет пароль пользователя DMU: и для веба, и для Subsonic-клиентов.",
    )
    parser.add_argument("--user", required=True, help="логин (без учёта регистра)")
    parser.add_argument(
        "--db", help="путь к базе; по умолчанию DMU_DB_PATH (или core/data/dmu.db)"
    )
    return parser


def _settings_with_db(settings: Settings, db: str | None) -> Settings:
    if not db:
        return settings
    return replace(settings, db_path=Path(db))


def read_password() -> str:
    """Два раза спрашивает пароль и проверяет, что это не заглушка.

    `getpass` печатает приглашение в stderr, а сам ввод не эхо-выводит: пароль
    не останется ни в логе сессии, ни в истории команд.
    """
    first = getpass.getpass("Новый пароль: ")
    if len(first) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"пароль короче {MIN_PASSWORD_LENGTH} символов — не меняю")
    if first.strip().lower() in PLACEHOLDER_PASSWORDS:
        raise ValueError("пароль из документации (changeme) не годится — не меняю")
    second = getpass.getpass("Повтори пароль: ")
    if first != second:
        raise ValueError("пароли не совпали — не меняю")
    return first


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = _settings_with_db(load_settings(), args.db)

    if not settings.db_path.is_file():
        print(
            f"база не найдена: {settings.db_path}. "
            "Запусти сервис один раз или укажи путь через --db / DMU_DB_PATH",
            file=sys.stderr,
        )
        return 1

    try:
        key = load_key(settings.secret_key)
    except SecretKeyError as exc:
        # Причина внятная (её же печатает сервис), секрета в тексте нет.
        print(str(exc), file=sys.stderr)
        return 1

    with connect(settings.db_path) as conn:
        row = user_by_username(conn, args.user)
        if row is None:
            print(
                f"пользователь {args.user!r} не найден. "
                "Логин сверяется без учёта регистра; список — в таблице users",
                file=sys.stderr,
            )
            return 1

        try:
            password = read_password()
        except (ValueError, EOFError, KeyboardInterrupt) as exc:
            # Ctrl+C и закрытый stdin — это не повод печатать traceback.
            print(f"\n{exc or 'отменено'}", file=sys.stderr)
            return 1

        try:
            set_password(conn, key, row["id"], password)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1

        print(f"пароль пользователя {row['username']!r} обновлён: оба секрета перезаписаны")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
