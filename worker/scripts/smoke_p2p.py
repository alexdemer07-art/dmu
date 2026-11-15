"""Живой smoke роя: три узла в одном процессе, файл собирается из двух источников.

Сеть и VPS не нужны: LoopbackClient передаёт offer/answer/ice внутри процесса.
Проверяется реальный aiortc, протокол `get(offset,length) → meta → чанки → done`,
лимит на пира и сверка sha256 всего файла.

Запуск из корня проекта:
    python -m worker.scripts.smoke_p2p
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import tempfile
import threading
from pathlib import Path

from worker import rtc
from worker.index import Index

logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")

SENDER_A = "pr_1111111111111111"
SENDER_B = "pr_2222222222222222"
RECEIVER = "pr_3333333333333333"

# Один пир не должен закрыть файл целиком: иначе это не рой.
PEER_LIMIT = 200_000


class LoopbackClient:
    """Сигналинг в памяти: то же, что HTTP, но без сети."""

    def __init__(self) -> None:
        self.boxes: dict[str, list[dict]] = {}
        self._lock = threading.Lock()

    def rtc_signal(
        self,
        peer_id: str,
        secret: str,
        *,
        session_id: str,
        to_peer: str,
        kind: str,
        payload: dict,
    ) -> dict:
        with self._lock:
            self.boxes.setdefault(to_peer, []).append(
                {
                    "session_id": session_id,
                    "from_peer": peer_id,
                    "kind": kind,
                    "payload": payload,
                }
            )
        return {"status": "ok"}

    def rtc_poll(self, peer_id: str, secret: str) -> list[dict]:
        with self._lock:
            items = list(self.boxes.get(peer_id, []))
            self.boxes[peer_id] = []
        return items


async def run() -> None:
    payload = b"RIFF" + bytes(range(256)) * 1200  # ~300 КБ
    assert len(payload) > PEER_LIMIT, "файл должен быть больше лимита на пира"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "song.mp3"
        source.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()

        client = LoopbackClient()
        senders = []
        for peer_id in (SENDER_A, SENDER_B):
            index = Index(root / f"index-{peer_id}.json")
            index.add("tr_1", source, digest, len(payload), "mp3", 10)
            senders.append(
                rtc.RtcSender(
                    client,
                    peer_id,
                    f"{peer_id}-secret",
                    index,
                    poll_seconds=0.02,
                    serve_limit=PEER_LIMIT,
                )
            )

        tasks = [asyncio.create_task(sender.run()) for sender in senders]
        try:
            received = await rtc._fetch_blob_swarm(
                client,
                RECEIVER,
                "receiver-secret",
                digest,
                [SENDER_A, SENDER_B],
                len(payload),
                root / "out.mp3",
                limit_bytes=PEER_LIMIT,
                parallel=2,
                poll_seconds=0.05,
                timeout=60,
            )
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            for sender in senders:
                await sender.stop()

        assert received is not None, "рой не собрал файл"
        assert received.read_bytes() == payload, "содержимое не совпало"
        assert rtc.file_sha256(received) == digest, "sha256 не совпал"

        served = {sender.peer_id: sender.bytes_served for sender in senders}
        print(f"отдано по пирам: {served} (лимит {PEER_LIMIT} на пира)")
        for peer_id, amount in served.items():
            assert amount <= PEER_LIMIT, f"пир {peer_id} отдал больше лимита"
            assert amount > 0, f"пир {peer_id} не участвовал в рое"
        assert sum(served.values()) == len(payload), "куски не сложились в целый файл"

        print(
            f"ok: {len(payload)} байт собрано из {len(served)} пиров, "
            f"sha256 совпал, лимит на пира соблюдён"
        )


if __name__ == "__main__":
    asyncio.run(run())
