"""Smoke P2P через реальный сигналинг на VPS.

Два узла живут в одном процессе (медиа идёт по loopback DataChannel), но
offer/answer/ice ходят через боевой `music.demerdxbx.ru`. Проверяется связка
`VpsClient` + `RtcSender` + `_fetch_blob` на живом сервере, а не на моке.

Запуск из корня проекта (нужен worker/.env с DMU_URL/USER/PASSWORD):
    python -m worker.scripts.smoke_p2p_remote
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import tempfile
from pathlib import Path

from worker import rtc
from worker.client import VpsClient
from worker.index import Index

logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
log = logging.getLogger("dmu.rtc.smoke")


def load_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")
    return env


async def run() -> None:
    root = Path(__file__).resolve().parent.parent
    env = load_env(root / ".env")
    client = VpsClient(
        env.get("DMU_URL", "https://music.demerdxbx.ru"),
        env["DMU_USER"],
        env["DMU_PASSWORD"],
    )

    sender_peer = client.register_peer("smoke-remote-sender")
    fetcher_peer = client.register_peer("smoke-remote-fetcher")

    payload = b"DMU-P2P-REMOTE" + bytes(range(256)) * 2000  # ~512 КБ
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        source = work / "sample.mp3"
        source.write_bytes(payload)
        digest = hashlib.sha256(payload).hexdigest()

        index = Index(work / "index.json")
        index.add("smoke-track", source, digest, len(payload), "mp3", 5)

        sender = rtc.RtcSender(
            client,
            sender_peer["peer_id"],
            sender_peer["peer_secret"],
            index,
            poll_seconds=0.3,
            serve_limit=len(payload),
        )
        serving = asyncio.create_task(sender.run())
        try:
            received = await rtc._fetch_blob_swarm(
                client,
                fetcher_peer["peer_id"],
                fetcher_peer["peer_secret"],
                digest,
                [sender_peer["peer_id"]],
                len(payload),
                work / "received.mp3",
                # Один пир на весь файл: проверяем сигналинг, а не арифметику роя.
                limit_bytes=len(payload),
                parallel=1,
                poll_seconds=0.2,
                timeout=30,
            )
        finally:
            serving.cancel()
            try:
                await serving
            except asyncio.CancelledError:
                pass
            await sender.stop()

        assert received is not None, "рой не собрал файл"
        assert received.read_bytes() == payload, "содержимое не совпало"
        print(f"ok: {len(payload)} байт через прод-сигналинг, sha256 совпал")


if __name__ == "__main__":
    asyncio.run(run())
