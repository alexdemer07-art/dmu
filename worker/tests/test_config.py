"""Настройки воркера: порт туннеля на VPS читается, валидируется и не выдумывается."""

from __future__ import annotations

import os

import pytest

from worker.config import _load_dotenv, load_settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("DMU_TUNNEL_PORT", "DMU_TUNNEL_URL", "DMU_PUBLIC_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)


def test_tunnel_port_is_read(monkeypatch):
    monkeypatch.setenv("DMU_TUNNEL_PORT", "18090")
    assert load_settings().tunnel_port == 18090


def test_tunnel_port_allows_whitespace(monkeypatch):
    monkeypatch.setenv("DMU_TUNNEL_PORT", " 1024 ")
    assert load_settings().tunnel_port == 1024


def test_tunnel_port_accepts_bounds(monkeypatch):
    monkeypatch.setenv("DMU_TUNNEL_PORT", "65535")
    assert load_settings().tunnel_port == 65535


@pytest.mark.parametrize("raw", ["", "   ", "0"])
def test_empty_or_zero_means_no_tunnel(monkeypatch, raw):
    monkeypatch.setenv("DMU_TUNNEL_PORT", raw)
    assert load_settings().tunnel_port is None


def test_tunnel_port_absent_by_default():
    settings = load_settings()
    assert settings.tunnel_port is None
    assert settings.tunnel_url is None


@pytest.mark.parametrize("raw", ["1023", "65536", "-1", "999999"])
def test_tunnel_port_out_of_range_is_rejected(monkeypatch, raw):
    monkeypatch.setenv("DMU_TUNNEL_PORT", raw)
    with pytest.raises(ValueError, match="DMU_TUNNEL_PORT"):
        load_settings()


def test_tunnel_port_garbage_is_rejected(monkeypatch):
    monkeypatch.setenv("DMU_TUNNEL_PORT", "abc")
    with pytest.raises(ValueError, match="ожидается число"):
        load_settings()


def test_tunnel_url_is_normalised(monkeypatch):
    monkeypatch.setenv("DMU_TUNNEL_URL", " https://music.demerdxbx.ru/ ")
    assert load_settings().tunnel_url == "https://music.demerdxbx.ru"


@pytest.mark.parametrize("raw", ["", "   "])
def test_empty_tunnel_url_is_none(monkeypatch, raw):
    monkeypatch.setenv("DMU_TUNNEL_URL", raw)
    assert load_settings().tunnel_url is None


# --- загрузка worker/.env -----------------------------------------------------


def test_dotenv_is_loaded(tmp_path, monkeypatch):
    monkeypatch.setenv("DMU_DOTENV", "1")
    monkeypatch.delenv("DMU_TUNNEL_PORT", raising=False)
    path = tmp_path / ".env"
    path.write_text("DMU_TUNNEL_PORT=18091\n", encoding="utf-8")

    _load_dotenv(path)

    assert os.environ["DMU_TUNNEL_PORT"] == "18091"


def test_dotenv_does_not_override_existing_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DMU_DOTENV", "1")
    monkeypatch.setenv("DMU_TUNNEL_PORT", "1234")
    path = tmp_path / ".env"
    path.write_text("DMU_TUNNEL_PORT=9999\n", encoding="utf-8")

    _load_dotenv(path)

    assert os.environ["DMU_TUNNEL_PORT"] == "1234", "окружение важнее файла"


def test_dotenv_can_be_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("DMU_DOTENV", "0")
    monkeypatch.delenv("DMU_TUNNEL_PORT", raising=False)
    path = tmp_path / ".env"
    path.write_text("DMU_TUNNEL_PORT=18091\n", encoding="utf-8")

    _load_dotenv(path)

    assert "DMU_TUNNEL_PORT" not in os.environ


# --- зеркала HitMo ------------------------------------------------------------


def test_mirrors_have_defaults(monkeypatch):
    monkeypatch.delenv("DMU_HITMO_MIRRORS", raising=False)
    assert load_settings().hitmo_mirrors == (
        "https://ru.hitmoz.org",
        "https://ru.hitmox.net",
    ), "первое рабочее зеркало — первым в списке"


def test_mirrors_are_read_in_order(monkeypatch):
    monkeypatch.setenv("DMU_HITMO_MIRRORS", " https://ru.hitmox.net/ , https://ru.hitmoz.org ")
    assert load_settings().hitmo_mirrors == (
        "https://ru.hitmox.net",
        "https://ru.hitmoz.org",
    )


def test_mirrors_accept_bare_hosts(monkeypatch):
    monkeypatch.setenv("DMU_HITMO_MIRRORS", "ru.hitmox.net")
    assert load_settings().hitmo_mirrors == ("https://ru.hitmox.net",)


@pytest.mark.parametrize("raw", ["", "   ", " , "])
def test_empty_mirrors_fall_back_to_defaults(monkeypatch, raw):
    monkeypatch.setenv("DMU_HITMO_MIRRORS", raw)
    assert load_settings().hitmo_mirrors == (
        "https://ru.hitmoz.org",
        "https://ru.hitmox.net",
    )
