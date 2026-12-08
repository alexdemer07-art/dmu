"""CLI пользователей: завести, сменить пароль, отключить, удалить, посмотреть активность.

Тесты идут без сервера: база — временный файл, настройки подменяются, вывод
читается из stdout. Проверяем именно контракт CLI (что человек увидит и что
останется в базе), а не реализацию argparse.
"""

from __future__ import annotations

import pytest

from app import invites, scripts_users, sessions, users
from app.config import Settings
from app.db import connect, init_db
from app.security import decrypt_secret, load_key, verify_password

USER = "owner"
PASSWORD = "owner-password"
SECRET = "9f2c1a7b4e8d0356c1b9a48e72d05f36ab7c9de103845f26b8c0a91d7e6f3428"


@pytest.fixture()
def cli(tmp_path, monkeypatch):
    """Подменяет настройки приложения на временную базу и отдаёт `main`."""
    settings = Settings(
        db_path=tmp_path / "data" / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=SECRET,
    )
    init_db(settings.db_path)
    with connect(settings.db_path) as conn:
        users.create_user(
            conn, load_key(SECRET), USER, PASSWORD, role="owner"
        )
    monkeypatch.setattr(scripts_users, "load_settings", lambda: settings)
    return settings


def test_list_shows_the_owner_with_activity_columns(cli, capsys):
    assert scripts_users.main(["list"]) == 0
    out = capsys.readouterr().out
    assert USER in out
    assert "owner" in out
    assert "слушал" in out


def test_list_says_so_when_there_are_no_users(tmp_path, monkeypatch, capsys):
    settings = Settings(
        db_path=tmp_path / "empty" / "dmu.db",
        user=USER,
        password=PASSWORD,
        host="127.0.0.1",
        port=8080,
        secret_key=SECRET,
    )
    init_db(settings.db_path)
    monkeypatch.setattr(scripts_users, "load_settings", lambda: settings)

    assert scripts_users.main(["list"]) == 0
    assert "пользователей нет" in capsys.readouterr().out


def test_add_creates_a_working_account_and_prints_the_password(cli, capsys):
    """Пароль печатается один раз и должен реально работать — и в вебе, и в Subsonic."""
    assert scripts_users.main(["add", "dasha"]) == 0
    out = capsys.readouterr().out
    assert "создан dasha" in out

    printed = out.split("пароль: ")[1].splitlines()[0].strip()
    assert len(printed) >= 20

    with connect(cli.db_path) as conn:
        row = users.user_by_username(conn, "dasha")
    assert row is not None
    assert row["role"] == "user"
    assert verify_password(printed, row["password_hash"]), "веб-вход не сойдётся"
    assert decrypt_secret(load_key(SECRET), row["subsonic_password_enc"]) == printed, "телефон не войдёт"


def test_add_refuses_a_duplicate_login(cli):
    assert scripts_users.main(["add", "dasha"]) == 0
    with pytest.raises(SystemExit):
        scripts_users.main(["add", "DASHA"])


def test_passwd_changes_the_stored_secrets(cli):
    assert scripts_users.main(["add", "dasha", "--password", "first-pass"]) == 0
    assert scripts_users.main(["passwd", "dasha", "--password", "second-pass"]) == 0

    with connect(cli.db_path) as conn:
        row = users.user_by_username(conn, "dasha")
    assert verify_password("second-pass", row["password_hash"])
    assert not verify_password("first-pass", row["password_hash"])
    assert decrypt_secret(load_key(SECRET), row["subsonic_password_enc"]) == "second-pass"


def test_disable_blocks_the_login_and_drops_sessions(cli):
    assert scripts_users.main(["add", "dasha"]) == 0
    with connect(cli.db_path) as conn:
        row = users.user_by_username(conn, "dasha")
        conn.execute(
            "INSERT INTO sessions(id, user_id, kind, token_hash, expires_at) "
            "VALUES('se_1', ?, 'web', 'h1', datetime('now', '+7 days'))",
            (row["id"],),
        )

    assert scripts_users.main(["disable", "dasha"]) == 0

    with connect(cli.db_path) as conn:
        row = users.user_by_username(conn, "dasha")
        sessions = conn.execute(
            "SELECT COUNT(*) AS n FROM sessions WHERE user_id = ?", (row["id"],)
        ).fetchone()["n"]
    assert row["disabled_at"] is not None
    assert sessions == 0, "после отключения старые сессии не должны жить"

    assert scripts_users.main(["enable", "dasha"]) == 0
    with connect(cli.db_path) as conn:
        assert users.user_by_username(conn, "dasha")["disabled_at"] is None


def test_owner_cannot_be_disabled_or_removed(cli):
    with pytest.raises(SystemExit):
        scripts_users.main(["disable", USER])
    with pytest.raises(SystemExit):
        scripts_users.main(["remove", USER, "--yes"])


def test_remove_deletes_the_user_and_their_data(cli):
    assert scripts_users.main(["add", "dasha"]) == 0
    with connect(cli.db_path) as conn:
        row = users.user_by_username(conn, "dasha")
        conn.execute(
            "INSERT INTO tracks(id, title) VALUES('tr_1', 'Трек')"
        )
        conn.execute(
            "INSERT INTO plays(user_id, track_id) VALUES(?, 'tr_1')", (row["id"],)
        )

    assert scripts_users.main(["remove", "dasha", "--yes"]) == 0

    with connect(cli.db_path) as conn:
        assert users.user_by_username(conn, "dasha") is None
        plays = conn.execute("SELECT COUNT(*) AS n FROM plays").fetchone()["n"]
    assert plays == 0, "прослушивания уходят вместе с пользователем (ON DELETE CASCADE)"


def test_kick_closes_sessions_without_touching_password(cli, capsys):
    """Потерянное устройство: доступ закрываем, пароль не трогаем."""
    with connect(cli.db_path) as conn:
        row = users.user_by_username(conn, USER)
        sessions.create_session(conn, row["id"])
        sessions.create_session(conn, row["id"])
        sessions.create_session(conn, row["id"])
        before = conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"]

    assert before == 3
    assert scripts_users.main(["kick", USER]) == 0

    out = capsys.readouterr().out
    assert "3" in out
    with connect(cli.db_path) as conn:
        after = conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"]
        stored = users.user_by_username(conn, USER)
    assert after == 0
    assert decrypt_secret(load_key(SECRET), stored["subsonic_password_enc"], stored["key_version"]) == PASSWORD


def test_invite_command_prints_link_and_creates_usable_code(cli, capsys):
    """`invite` — замена ручному заведению учётки: печатает ссылку, код годен."""
    assert scripts_users.main(["invite", "--url", "https://music.example", "--by", "owner"]) == 0
    out = capsys.readouterr().out
    assert "https://music.example/invite/" in out
    code = out.split("/invite/", 1)[1].split()[0]
    with connect(cli.db_path) as conn:
        row = invites.find_invite(conn, code)
        assert row is not None
        assert invites.invite_usable(row)
        assert row["role"] == "user"
        assert row["max_uses"] == 1


def test_shared_invite_has_no_expiry_and_many_uses(cli, capsys):
    """`--shared` — общая ссылка: сотни регистраций, без срока, отзывается."""
    assert scripts_users.main(["invite", "--shared", "--url", "https://music.example"]) == 0
    out = capsys.readouterr().out
    code = out.split("/invite/", 1)[1].split()[0]
    with connect(cli.db_path) as conn:
        row = invites.find_invite(conn, code)
        assert row is not None
        assert row["max_uses"] == invites.MAX_MAX_USES
        assert row["expires_at"] is None
        assert invites.invite_usable(row)
        invite_id = row["id"]

    assert scripts_users.main(["invites"]) == 0
    listing = capsys.readouterr().out
    assert invite_id in listing
    assert "живой" in listing

    assert scripts_users.main(["revoke", invite_id]) == 0
    with connect(cli.db_path) as conn:
        assert not invites.invite_usable(invites.find_invite(conn, code))
