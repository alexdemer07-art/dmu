"""Клиент VPS: параметры авторизации, разбор ответов, ошибки. Сеть подменяется."""

from __future__ import annotations

import json

import httpx
import pytest

from worker.client import VpsClient, VpsError


def make_client(handler) -> VpsClient:
    return VpsClient(
        "https://music.example",
        "demer",
        "secret",
        transport=httpx.MockTransport(handler),
    )


def test_auth_params_are_sent():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"job": None})

    client = make_client(handler)
    assert client.next_job() is None
    assert "u=demer" in seen["url"]
    assert "p=secret" in seen["url"]
    assert "c=dmu-worker" in seen["url"]
    assert "f=json" in seen["url"]


def test_finish_job_posts_body():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"status": "ok"})

    client = make_client(handler)
    client.finish_job(7, state="done", path="C:/m/1.mp3", sha256="a" * 64)

    assert seen["method"] == "POST"
    assert seen["body"]["state"] == "done"
    assert seen["body"]["sha256"] == "a" * 64


def test_subsonic_error_is_raised():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "subsonic-response": {
                    "status": "failed",
                    "error": {"code": 40, "message": "Wrong username or password"},
                }
            },
        )

    with pytest.raises(VpsError, match="Wrong username"):
        make_client(handler).next_job()


def test_http_error_is_raised():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    with pytest.raises(VpsError, match="500"):
        make_client(handler).next_job()


def test_network_errors_are_wrapped():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(VpsError, match="недоступен"):
        make_client(handler).next_job()


def test_have_sends_shares_and_endpoint():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["secret"] = request.headers.get("x-peer-secret")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"status": "ok", "shared": 1})

    client = make_client(handler)
    client.have("pr_1", "peer-secret", [{"hash": "a" * 64, "size": 1}], "https://peer.example:9100")

    assert seen["path"] == "/api/network/pr_1/have"
    assert seen["secret"] == "peer-secret"
    assert seen["body"]["blobs"][0]["hash"] == "a" * 64
    assert seen["body"]["endpoint"] == "https://peer.example:9100"
    assert seen["body"]["full"] is True


def test_have_marks_partial_update():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"status": "ok", "shared": 0})

    make_client(handler).have("pr_1", "s", [], None, full=False)
    assert seen["body"]["full"] is False
    assert seen["body"]["blobs"] == []


def test_register_peer_sends_tunnel_fields():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"peer_id": "pr_1", "peer_secret": "s"})

    make_client(handler).register_peer(
        "pc", "https://peer.example:9100", tunnel_url="https://music.example", tunnel_port=8091
    )

    assert seen["path"] == "/api/network/register"
    assert seen["body"]["name"] == "pc"
    assert seen["body"]["endpoint"] == "https://peer.example:9100"
    assert seen["body"]["tunnel_url"] == "https://music.example"
    assert seen["body"]["tunnel_port"] == 8091


def test_register_peer_without_tunnel_sends_old_body():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"peer_id": "pr_1", "peer_secret": "s"})

    make_client(handler).register_peer("pc")

    assert seen["body"] == {"name": "pc", "endpoint": None}, "null-полей туннеля быть не должно"


def test_have_sends_tunnel_fields():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"status": "ok", "shared": 0})

    make_client(handler).have(
        "pr_1", "s", [], None, tunnel_url="https://music.example", tunnel_port=8092
    )

    assert seen["body"]["tunnel_url"] == "https://music.example"
    assert seen["body"]["tunnel_port"] == 8092


def test_have_without_tunnel_keeps_old_body():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"status": "ok", "shared": 0})

    make_client(handler).have("pr_1", "s", [], None)

    assert seen["body"] == {"blobs": [], "endpoint": None, "full": True}


def test_tunnel_port_alone_is_sent():
    """Адрес туннеля сервер умеет собрать сам из порта — тогда шлём только порт."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"peer_id": "pr_1", "peer_secret": "s"})

    make_client(handler).register_peer("pc", None, tunnel_port=8093)

    assert seen["body"]["tunnel_port"] == 8093
    assert "tunnel_url" not in seen["body"]
