"""Распределённая сеть: кто какие файлы имеет.

VPS ничего не хранит и не передаёт — только индекс. Идентичность файла — sha256,
идентичность узла — `peer_id` + секрет, который выдаётся один раз и хранится у узла.

Узел без секрета не может ни подтвердить свои файлы, ни подменить чужой endpoint:
именно эта дыра была в первой версии индекса.
"""

from __future__ import annotations

import hashlib
import ipaddress
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field

from ..db import connect
from ..sharing import visible_peer_condition
from ..subsonic import SubsonicError, current_user, safe_eq
from ..users import Principal

router = APIRouter()

HASH_PATTERN = r"^[0-9a-f]{64}$"

# Лимиты: без них один кривой узел забивает базу миллионами строк.
MAX_BLOBS_PER_CALL = 500
MAX_SHARES_PER_PEER = 20000

PRIVATE_HOSTNAMES = ("localhost", "127.0.0.1", "::1", "0.0.0.0")

# `endpoint` — публичный адрес узла, `tunnel_*` — его обратный SSH-туннель до
# VPS. Это разные вещи с точностью до наоборот: loopback в `endpoint` был бы
# SSRF, а в `tunnel_url` — единственный законный адрес, потому что по нему
# ходит сам сервер. Порт туннеля выбирает ПК, поэтому нижняя граница — 1024:
# привилегированные порты на VPS заняты сервисом и SSH.
TUNNEL_HOST = "127.0.0.1"
MIN_TUNNEL_PORT = 1024
MAX_TUNNEL_PORT = 65535


class BlobInfo(BaseModel):
    hash: str = Field(pattern=HASH_PATTERN)
    size: int | None = None
    suffix: str | None = None
    duration: int | None = None
    bitrate: int | None = None
    track_id: str | None = None


class RegisterRequest(BaseModel):
    name: str | None = None
    endpoint: str | None = None
    # Обратный туннель узла до VPS: `stream`/`download` пойдут именно туда.
    tunnel_url: str | None = None
    tunnel_port: int | None = None


class HaveRequest(BaseModel):
    blobs: list[BlobInfo] = Field(default_factory=list)
    endpoint: str | None = None
    # full=True — это полный список узла; всё, чего в нём нет, перестаёт раздаваться.
    full: bool = True
    # `None` — не трогать сохранённый туннель (старый воркер их не шлёт),
    # пустая строка в `tunnel_url` — явное «туннеля больше нет».
    tunnel_url: str | None = None
    tunnel_port: int | None = None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _online_since(ttl: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=ttl)).strftime("%Y-%m-%d %H:%M:%S")


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def validate_endpoint(endpoint: str | None) -> str | None:
    """Пропускает только http(s) на публичный хост: иначе это готовый SSRF-примитив."""
    if not endpoint:
        return None
    parts = urlsplit(endpoint)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SubsonicError(10, "endpoint должен быть http(s) URL с хостом")

    host = parts.hostname.lower()
    if host in PRIVATE_HOSTNAMES or host.endswith(".local") or host.endswith(".internal"):
        raise SubsonicError(10, "endpoint не может указывать на локальный адрес")

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return endpoint  # доменное имя: разрешать DNS на 1 vCPU не будем

    if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved:
        raise SubsonicError(10, "endpoint не может указывать на приватный адрес")
    return endpoint


def validate_tunnel(url: str | None, port: int | None) -> tuple[str | None, int | None]:
    """Проверяет обратный туннель узла и приводит пару к канону.

    Сервер сам ходит по этому адресу, поэтому правила узкие: только `http`,
    только loopback, только явный порт 1024–65535. Иначе `tunnel_url` стал бы
    способом заставить VPS стучаться куда угодно (SSRF) от имени владельца узла.

    Возвращает `(None, None)` в двух случаях: «поля не передали» (`None`) и
    «туннеля нет» (пустая строка). Разница важна вызывающему: `have` различает
    «не трогать» и «стереть», поэтому решает до вызова.
    """
    if url == "":
        # Явная очистка: порт уже не имеет значения.
        return None, None
    if url is None and port is None:
        return None, None

    resolved = port
    if url is not None:
        parts = urlsplit(url)
        if parts.scheme != "http":
            raise SubsonicError(10, f"tunnel_url может быть только http://{TUNNEL_HOST}:<порт>")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise SubsonicError(10, "tunnel_url не может содержать логин, query или fragment")
        if parts.path not in ("", "/"):
            raise SubsonicError(10, "tunnel_url не может содержать путь")
        if (parts.hostname or "").lower() != TUNNEL_HOST:
            raise SubsonicError(
                10, f"tunnel_url может указывать только на {TUNNEL_HOST}: туннель ведёт на сам VPS"
            )
        try:
            url_port = parts.port
        except ValueError:
            raise SubsonicError(10, "tunnel_url: порт вне диапазона") from None
        if url_port is None:
            raise SubsonicError(10, "tunnel_url должен содержать порт")
        if port is not None and port != url_port:
            raise SubsonicError(10, "tunnel_url и tunnel_port расходятся")
        resolved = url_port

    if resolved is None:
        raise SubsonicError(10, "нужен tunnel_port")
    if not MIN_TUNNEL_PORT <= resolved <= MAX_TUNNEL_PORT:
        raise SubsonicError(
            10, f"tunnel_port должен быть в диапазоне {MIN_TUNNEL_PORT}..{MAX_TUNNEL_PORT}"
        )
    return f"http://{TUNNEL_HOST}:{resolved}", resolved


def _require_peer(conn: sqlite3.Connection, peer_id: str, secret: str | None) -> sqlite3.Row:
    peer = conn.execute(
        "SELECT id, secret_hash, endpoint FROM peers WHERE id = ?", (peer_id,)
    ).fetchone()
    if peer is None:
        raise SubsonicError(70, f"Unknown peer: {peer_id}")
    if not peer["secret_hash"]:
        raise SubsonicError(50, "Peer has no secret: register again")
    if not secret or not safe_eq(hash_secret(secret), peer["secret_hash"]):
        raise SubsonicError(50, "Peer secret is wrong")
    return peer


@router.post("/network/register")
def register(
    request: Request,
    body: RegisterRequest,
    user: Principal = Depends(current_user),
) -> object:
    """Новый узел. Секрет показывается один раз, в базе лежит только его хеш."""
    peer_id = f"pr_{secrets.token_hex(8)}"
    peer_secret = secrets.token_urlsafe(32)
    endpoint = validate_endpoint(body.endpoint)
    tunnel_url, tunnel_port = validate_tunnel(body.tunnel_url, body.tunnel_port)

    with connect(request.app.state.settings.db_path) as conn:
        conn.execute(
            "INSERT INTO peers(id, user_id, name, endpoint, secret_hash, tunnel_url, "
            "tunnel_port, last_seen) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (
                peer_id,
                user.user_id,
                body.name,
                endpoint,
                hash_secret(peer_secret),
                tunnel_url,
                tunnel_port,
                _now(),
            ),
        )

    return {"peer_id": peer_id, "peer_secret": peer_secret, "name": body.name}


@router.post("/network/{peer_id}/have")
def have(
    request: Request,
    peer_id: str,
    body: HaveRequest,
    x_peer_secret: str | None = Header(default=None),
) -> object:
    """Узел подтверждает свои файлы. Это же его пульс.

    `full=True` — полный список: всё, чего в нём нет, снимается с раздачи.
    `full=False` — только дополнения, дешёвый пульс без пересылки всей библиотеки.
    """
    if len(body.blobs) > MAX_BLOBS_PER_CALL:
        raise SubsonicError(10, f"Слишком много файлов за раз: максимум {MAX_BLOBS_PER_CALL}")

    endpoint = validate_endpoint(body.endpoint)
    # Валидируем до записи даже когда поля пустые: кривой туннель должен падать
    # с кодом 10, а не молча сохраняться половиной.
    tunnel_url, tunnel_port = validate_tunnel(body.tunnel_url, body.tunnel_port)
    tunnel_given = body.tunnel_url is not None or body.tunnel_port is not None

    with connect(request.app.state.settings.db_path) as conn:
        _require_peer(conn, peer_id, x_peer_secret)

        total = conn.execute(
            "SELECT COUNT(*) AS n FROM peer_blobs WHERE peer_id = ?", (peer_id,)
        ).fetchone()["n"]
        if total + len(body.blobs) > MAX_SHARES_PER_PEER:
            raise SubsonicError(10, f"Узел раздаёт слишком много: лимит {MAX_SHARES_PER_PEER}")

        for blob in body.blobs:
            conn.execute(
                "INSERT INTO blobs(hash, size, suffix, duration, bitrate) VALUES(?, ?, ?, ?, ?) "
                "ON CONFLICT(hash) DO UPDATE SET "
                "size = COALESCE(blobs.size, excluded.size), "
                "suffix = COALESCE(blobs.suffix, excluded.suffix), "
                "duration = COALESCE(blobs.duration, excluded.duration), "
                "bitrate = COALESCE(blobs.bitrate, excluded.bitrate)",
                (blob.hash, blob.size, blob.suffix, blob.duration, blob.bitrate),
            )
            if blob.track_id:
                known = conn.execute("SELECT 1 FROM tracks WHERE id = ?", (blob.track_id,)).fetchone()
                if known is not None:
                    conn.execute(
                        "INSERT OR IGNORE INTO track_blobs(track_id, hash) VALUES(?, ?)",
                        (blob.track_id, blob.hash),
                    )
            conn.execute(
                "INSERT INTO peer_blobs(peer_id, hash, last_seen) VALUES(?, ?, ?) "
                "ON CONFLICT(peer_id, hash) DO UPDATE SET last_seen = excluded.last_seen",
                (peer_id, blob.hash, _now()),
            )

        if body.full:
            keep = [blob.hash for blob in body.blobs]
            if keep:
                placeholders = ",".join("?" * len(keep))
                conn.execute(
                    f"DELETE FROM peer_blobs WHERE peer_id = ? AND hash NOT IN ({placeholders})",
                    (peer_id, *keep),
                )
            else:
                conn.execute("DELETE FROM peer_blobs WHERE peer_id = ?", (peer_id,))

        conn.execute(
            "UPDATE peers SET last_seen = ?, endpoint = COALESCE(?, endpoint) WHERE id = ?",
            (_now(), endpoint, peer_id),
        )
        if tunnel_given:
            # Пустая строка в `tunnel_url` уже превратилась в (None, None) —
            # это явное «туннеля больше нет». Отсутствие полей оставляет
            # сохранённый адрес: старый воркер их не шлёт вовсе.
            conn.execute(
                "UPDATE peers SET tunnel_url = ?, tunnel_port = ? WHERE id = ?",
                (tunnel_url, tunnel_port, peer_id),
            )

    return {"status": "ok", "shared": len(body.blobs), "full": body.full}


@router.get("/network/{hash}/peers")
def lookup(
    request: Request, hash: str, user: Principal = Depends(current_user)
) -> object:
    """Кто прямо сейчас может отдать этот файл. Пусто — значит идём в интернет.

    `endpoint` чужого узла наружу не отдаётся: клиенту для WebRTC достаточно
    `peer_id` плюс сигналинга, а адрес узла — это и его приватность, и SSRF-цель.
    Фильтр `endpoint IS NOT NULL` остаётся: он означает «узел публикует адрес,
    значит до него есть чем дотянуться» — по нему же считает `availability`.

    Видно не всех: свой узел виден всегда, чужой — по `share_scope`
    (`sharing.visible_peer_condition`). Чужой `private`-узел не должен всплывать
    даже списком идентификаторов: это библиотека другого человека.
    """
    ttl = request.app.state.settings.peer_ttl_seconds
    since = _online_since(ttl)
    visible, visible_params = visible_peer_condition(user.user_id)

    with connect(request.app.state.settings.db_path) as conn:
        blob = conn.execute("SELECT * FROM blobs WHERE hash = ?", (hash,)).fetchone()
        if blob is None:
            raise SubsonicError(70, "Unknown blob")

        rows = conn.execute(
            f"""
            SELECT p.id, p.name, p.last_seen
            FROM peer_blobs pb
            JOIN peers p ON p.id = pb.peer_id
            WHERE pb.hash = ?
              AND p.last_seen >= ?
              AND (pb.last_seen IS NULL OR pb.last_seen >= ?)
              AND p.endpoint IS NOT NULL
              AND {visible}
            ORDER BY p.last_seen DESC
            """,
            (hash, since, since, *visible_params),
        ).fetchall()

    return {
        "blob": {
            "hash": blob["hash"],
            "size": blob["size"],
            "suffix": blob["suffix"],
            "duration": blob["duration"],
            "bitrate": blob["bitrate"],
        },
        "ttl_seconds": ttl,
        "peers": [
            {
                "peer_id": row["id"],
                "name": row["name"],
                "last_seen": row["last_seen"],
            }
            for row in rows
        ],
    }


@router.get("/network/stats")
def stats(request: Request, user: Principal = Depends(current_user)) -> object:
    """Сводка по сети — только по тем узлам, которые этому пользователю видны.

    `blobs` считаем по всему каталогу: файл — это общая сущность. А `peers`,
    `peers_online` и `shares` — по видимым: иначе счётчик рассказывал бы, сколько
    чужих узлов и файлов есть на сервере, хотя сами они скрыты.
    """
    ttl = request.app.state.settings.peer_ttl_seconds
    since = _online_since(ttl)
    visible, visible_params = visible_peer_condition(user.user_id)
    with connect(request.app.state.settings.db_path) as conn:
        blobs = conn.execute("SELECT COUNT(*) AS n FROM blobs").fetchone()["n"]
        peers = conn.execute(
            f"SELECT COUNT(*) AS n FROM peers p WHERE {visible}", visible_params
        ).fetchone()["n"]
        online = conn.execute(
            f"SELECT COUNT(*) AS n FROM peers p WHERE p.last_seen >= ? AND {visible}",
            (since, *visible_params),
        ).fetchone()["n"]
        shares = conn.execute(
            f"SELECT COUNT(*) AS n FROM peer_blobs pb JOIN peers p ON p.id = pb.peer_id "
            f"WHERE {visible}",
            visible_params,
        ).fetchone()["n"]

    return {
        "blobs": blobs,
        "peers": peers,
        "peers_online": online,
        "shares": shares,
        "ttl_seconds": ttl,
        "limits": {"blobs_per_call": MAX_BLOBS_PER_CALL, "shares_per_peer": MAX_SHARES_PER_PEER},
    }
