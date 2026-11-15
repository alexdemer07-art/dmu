"""Создание ссылки-приглашения из командной строки.

Запуск из каталога `core/` (там, где лежит `app/`):

    python -m app.tools.invite --ttl 168 --uses 1 --role user

Ссылка печатается один раз и больше нигде не находится: в базе лежит только
`sha256(код)`. Потерял ссылку — создай новую, а старую отзови.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from ..config import Settings, load_settings
from ..db import connect
from ..invites import (
    ALLOWED_ROLES,
    DEFAULT_MAX_USES,
    DEFAULT_TTL_HOURS,
    InviteError,
    create_invite,
    invite_url,
)
from ..users import owner_row

PROG = "python -m app.tools.invite"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Создаёт инвайт-ссылку для регистрации нового пользователя DMU.",
    )
    parser.add_argument(
        "--ttl",
        type=int,
        default=DEFAULT_TTL_HOURS,
        help=f"срок жизни в часах, 0 — без срока (по умолчанию {DEFAULT_TTL_HOURS})",
    )
    parser.add_argument(
        "--uses",
        type=int,
        default=DEFAULT_MAX_USES,
        help=f"сколько раз можно зарегистрироваться по ссылке (по умолчанию {DEFAULT_MAX_USES})",
    )
    parser.add_argument(
        "--role",
        choices=ALLOWED_ROLES,
        default="user",
        help="роль нового пользователя; owner — только для аварийного второго владельца",
    )
    parser.add_argument(
        "--base-url",
        help="внешний адрес сервиса для ссылки; по умолчанию DMU_PUBLIC_URL",
    )
    parser.add_argument(
        "--db", help="путь к базе; по умолчанию DMU_DB_PATH (или core/data/dmu.db)"
    )
    return parser


def _settings_with_db(settings: Settings, db: str | None) -> Settings:
    if not db:
        return settings
    return replace(settings, db_path=Path(db))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = _settings_with_db(load_settings(), args.db)
    base_url = args.base_url or settings.public_url

    if not settings.db_path.is_file():
        print(
            f"база не найдена: {settings.db_path}. "
            "Запусти сервис один раз или укажи путь через --db / DMU_DB_PATH",
            file=sys.stderr,
        )
        return 1

    with connect(settings.db_path) as conn:
        owner = owner_row(conn)
        if owner is None:
            # Без владельца инвайт привязать не к кому: сначала bootstrap.
            print(
                "в базе нет владельца: запусти сервис один раз, чтобы он создался "
                "из DMU_USER/DMU_PASSWORD",
                file=sys.stderr,
            )
            return 1

        try:
            invite_id, code = create_invite(
                conn,
                owner["id"],
                role=args.role,
                max_uses=args.uses,
                # 0 часов — «без срока»: None в expires_at, а не дата в прошлом.
                ttl_hours=args.ttl or None,
            )
        except (ValueError, InviteError) as exc:
            print(str(exc), file=sys.stderr)
            return 1

    ttl_text = f"{args.ttl} ч" if args.ttl else "без срока"
    print(f"Инвайт {invite_id} создан владельцем {owner['username']!r}")
    print(f"Ссылка:  {invite_url(code, base_url)}")
    print(f"Код:     {code}")
    print(f"Действует: {ttl_text}, использований: {args.uses}, роль: {args.role}")
    print("Код показывается один раз: в базе лежит только его хеш.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
