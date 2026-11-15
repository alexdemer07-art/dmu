"""CLI смены пароля: `python -m app.tools.passwd --user <login>`.

Проверяем то, ради чего команда существует: после неё работают оба способа
входа (пароль и `t`+`s`), а сам пароль нигде не печатается.
"""

from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect
from app.main import create_app
from app.tools import passwd as passwd_tool

USER = "alice"
OLD = "old-password"
NEW = "brand-new-password"


def make_client(tmp_path, secret_key) -> TestClient:
    settings = Settings(
        db_path=tmp_path / "dmu.db",
        user=USER,
        password=OLD,
        host="127.0.0.1",
        port=8080,
        secret_key=secret_key,
    )
    return TestClient(create_app(settings))


def params(password=OLD) -> dict:
    return {"u": USER, "p": password, "v": "1.15.0", "c": "test", "f": "json"}


def code(response) -> int:
    return response.json()["subsonic-response"]["error"]["code"]


def fake_prompts(monkeypatch, *answers: str) -> list[str]:
    """Подменяет getpass: в тестах нет терминала, а echo пароля мы и так не читаем."""
    remaining = list(answers)
    prompts: list[str] = []

    def getpass(prompt: str = "Password: ") -> str:
        prompts.append(prompt)
        if not remaining:
            raise EOFError("нет ввода")
        return remaining.pop(0)

    monkeypatch.setattr(passwd_tool.getpass, "getpass", getpass)
    return prompts


def test_cli_changes_password_for_both_secrets(tmp_path, secret_key, monkeypatch, capsys):
    client = make_client(tmp_path, secret_key)
    fake_prompts(monkeypatch, NEW, NEW)

    assert passwd_tool.main(["--user", USER, "--db", str(tmp_path / "dmu.db")]) == 0

    printed = capsys.readouterr()
    assert NEW not in printed.out + printed.err, "пароль не печатаем"

    assert code(client.get("/rest/ping.view", params=params(OLD))) == 40
    assert (
        client.get("/rest/ping.view", params=params(NEW)).json()["subsonic-response"]["status"]
        == "ok"
    )

    salt = "salt-2"
    token = hashlib.md5((NEW + salt).encode()).hexdigest()
    body = client.get(
        "/rest/ping.view", params={"u": USER, "t": token, "s": salt, "v": "1.15.0", "c": "t", "f": "json"}
    ).json()["subsonic-response"]
    assert body["status"] == "ok", "Subsonic-пароль перешифрован тем же ключом"


def test_cli_username_is_case_insensitive(tmp_path, secret_key, monkeypatch):
    make_client(tmp_path, secret_key)
    fake_prompts(monkeypatch, NEW, NEW)

    assert passwd_tool.main(["--user", "ALICE", "--db", str(tmp_path / "dmu.db")]) == 0

    with connect(tmp_path / "dmu.db") as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE username = ?", (USER,)).fetchone()
    assert row is not None


def test_cli_rejects_mismatched_confirmation(tmp_path, secret_key, monkeypatch, capsys):
    make_client(tmp_path, secret_key)
    fake_prompts(monkeypatch, NEW, NEW + "-другое")

    assert passwd_tool.main(["--user", USER, "--db", str(tmp_path / "dmu.db")]) == 1
    assert "не совпали" in capsys.readouterr().err


def test_cli_rejects_short_and_placeholder_password(tmp_path, secret_key, monkeypatch, capsys):
    client = make_client(tmp_path, secret_key)

    fake_prompts(monkeypatch, "short", "short")
    assert passwd_tool.main(["--user", USER, "--db", str(tmp_path / "dmu.db")]) == 1
    assert "короче" in capsys.readouterr().err

    fake_prompts(monkeypatch, "changeme", "changeme")
    assert passwd_tool.main(["--user", USER, "--db", str(tmp_path / "dmu.db")]) == 1
    assert "changeme" in capsys.readouterr().err

    # Старый пароль не тронут обеими попытками.
    assert (
        client.get("/rest/ping.view", params=params()).json()["subsonic-response"]["status"]
        == "ok"
    )


def test_cli_reports_unknown_user(tmp_path, secret_key, monkeypatch, capsys):
    make_client(tmp_path, secret_key)
    prompts = fake_prompts(monkeypatch, NEW, NEW)

    assert passwd_tool.main(["--user", "nobody", "--db", str(tmp_path / "dmu.db")]) == 1
    assert "не найден" in capsys.readouterr().err
    assert prompts == [], "пароль спрашиваем только у существующего пользователя"


def test_cli_reports_missing_database(tmp_path, capsys):
    missing = tmp_path / "nope" / "dmu.db"

    assert passwd_tool.main(["--user", USER, "--db", str(missing)]) == 1
    assert "база не найдена" in capsys.readouterr().err
    assert not missing.exists(), "CLI не должен создавать пустую базу"


def test_cli_requires_user_argument(capsys):
    with pytest.raises(SystemExit) as exit_info:
        passwd_tool.main([])

    assert exit_info.value.code == 2
    assert "--user" in capsys.readouterr().err
