"""Сигналинг WebRTC: сервер передаёт offer/answer/ice между узлами.

Транспорт выбран так (см. decisions.md): медиа идёт напрямую пир→пир, а VPS
остаётся сигнальным сервером. Он не видит ни байта аудио и не хранит SDP
дольше TTL — сессия установления соединения живёт секунды, не часы.

Доставка at-least-once: сообщение помечается delivered_at, но не удаляется
сразу. Дубль ICE-кандидата безвреден, а потеря offer стоит лишней попытки.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Literal

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, Field

from ..db import connect
from ..subsonic import SubsonicError
from .network import _require_peer

router = APIRouter()

# SDP обычно 2–8 КБ, ICE-кандидат — сотни байт. 64 КБ — потолок с запасом.
MAX_SIGNAL_BYTES = 64 * 1024
# Сколько недоставленных сообщений держим на один узел: защита от заваливания ящика.
MAX_PENDING_SIGNALS = 200
MAX_POLL_BATCH = 100
# Сигналинг нужен только на время установки соединения. Просроченное — мусор.
SIGNAL_TTL_SECONDS = 120

PEER_PATTERN = r"^pr_[0-9a-f]{16}$"
SESSION_PATTERN = r"^[A-Za-z0-9_-]{8,64}$"
SignalKind = Literal["offer", "answer", "ice", "bye"]


class SignalRequest(BaseModel):
    session_id: str = Field(pattern=SESSION_PATTERN)
    from_peer: str = Field(pattern=PEER_PATTERN)
    to_peer: str = Field(pattern=PEER_PATTERN)
    kind: SignalKind
    payload: dict


def _cleanup(conn: sqlite3.Connection) -> None:
    """Просроченные сигналы не нужны: соединение либо установилось, либо нет."""
    conn.execute(
        "DELETE FROM rtc_signals WHERE created_at < datetime('now', ?)",
        (f"-{SIGNAL_TTL_SECONDS} seconds",),
    )


@router.post("/rtc/signal")
def signal(
    request: Request,
    body: SignalRequest,
    x_peer_secret: str | None = Header(default=None),
) -> object:
    """Узел отправляет сигнал другому узлу. Секрет доказывает, что он — это он."""
    if body.from_peer == body.to_peer:
        raise SubsonicError(10, "Нельзя сигналить самому себе")

    payload = json.dumps(body.payload, ensure_ascii=False)
    if len(payload.encode("utf-8")) > MAX_SIGNAL_BYTES:
        raise SubsonicError(10, f"Слишком большое сообщение: максимум {MAX_SIGNAL_BYTES} байт")

    with connect(request.app.state.settings.db_path) as conn:
        _require_peer(conn, body.from_peer, x_peer_secret)

        target = conn.execute("SELECT 1 FROM peers WHERE id = ?", (body.to_peer,)).fetchone()
        if target is None:
            raise SubsonicError(70, f"Unknown peer: {body.to_peer}")

        _cleanup(conn)

        pending = conn.execute(
            "SELECT COUNT(*) AS n FROM rtc_signals WHERE to_peer = ? AND delivered_at IS NULL",
            (body.to_peer,),
        ).fetchone()["n"]
        if pending >= MAX_PENDING_SIGNALS:
            raise SubsonicError(50, "У адресата слишком много непрочитанных сигналов")

        cursor = conn.execute(
            "INSERT INTO rtc_signals(session_id, from_peer, to_peer, kind, payload) "
            "VALUES(?, ?, ?, ?, ?)",
            (body.session_id, body.from_peer, body.to_peer, body.kind, payload),
        )
        signal_id = cursor.lastrowid

    return {"status": "ok", "signal_id": signal_id}


@router.get("/rtc/poll")
def poll(
    request: Request,
    peer_id: str,
    x_peer_secret: str | None = Header(default=None),
) -> object:
    """Забрать входящие сигналы. Помечаем доставленными, но не удаляем.

    at-least-once: клиент переживёт дубль, а молча потерянный offer — нет.
    """
    with connect(request.app.state.settings.db_path) as conn:
        _require_peer(conn, peer_id, x_peer_secret)
        _cleanup(conn)

        rows = conn.execute(
            "SELECT id, session_id, from_peer, kind, payload, created_at "
            "FROM rtc_signals WHERE to_peer = ? AND delivered_at IS NULL "
            "ORDER BY id LIMIT ?",
            (peer_id, MAX_POLL_BATCH),
        ).fetchall()

        if rows:
            ids = [row["id"] for row in rows]
            placeholders = ",".join("?" * len(ids))
            conn.execute(
                f"UPDATE rtc_signals SET delivered_at = datetime('now') "
                f"WHERE id IN ({placeholders})",
                ids,
            )

    return {
        "signals": [
            {
                "id": row["id"],
                "session_id": row["session_id"],
                "from_peer": row["from_peer"],
                "kind": row["kind"],
                "payload": json.loads(row["payload"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]
    }


@router.get("/rtc/stats")
def stats(request: Request) -> object:
    with connect(request.app.state.settings.db_path) as conn:
        _cleanup(conn)
        pending = conn.execute(
            "SELECT COUNT(*) AS n FROM rtc_signals WHERE delivered_at IS NULL"
        ).fetchone()["n"]
        total = conn.execute("SELECT COUNT(*) AS n FROM rtc_signals").fetchone()["n"]

    return {
        "signals_total": total,
        "signals_pending": pending,
        "ttl_seconds": SIGNAL_TTL_SECONDS,
        "limits": {
            "signal_bytes": MAX_SIGNAL_BYTES,
            "pending_per_peer": MAX_PENDING_SIGNALS,
            "poll_batch": MAX_POLL_BATCH,
        },
    }
