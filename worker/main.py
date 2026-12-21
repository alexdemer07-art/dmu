"""Воркер: пульс, очередь заданий, скачивание, отдача файлов.

Запуск:
    python -m worker.main            # цикл: пульс + задания, плюс HTTP на порту
    python -m worker.main --once     # один проход и выход
    python -m worker.main --serve    # только отдавать файлы
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import sys
import threading
import time
from pathlib import Path

import uvicorn

from . import library, resolver, rtc
from .client import VpsClient, VpsError
from .config import WorkerSettings, load_settings
from .index import Index
from .server import build_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
# httpx пишет полный URL на INFO — а в нём пароль (авторизация Subsonic живёт в query).
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
log = logging.getLogger("dmu.worker")


class Worker:
    def __init__(self, settings: WorkerSettings, client: VpsClient | None = None) -> None:
        self.settings = settings
        self.index = Index(settings.index_path)
        self.client = client or VpsClient(settings.vps_url, settings.user, settings.password)
        self._last_snapshot: str | None = None
        self._rtc_thread: threading.Thread | None = None

    # --- сеть ---

    def ensure_peer(self) -> str:
        if self.index.peer_id and self.index.peer_secret:
            return self.index.peer_id
        try:
            payload = self.client.register_peer(
                self.settings.peer_name,
                self.settings.public_endpoint,
                tunnel_url=self.settings.tunnel_url,
                tunnel_port=self.settings.tunnel_port,
            )
        except VpsError as exc:
            raise SystemExit(f"не смог зарегистрировать узел: {exc}") from exc

        peer_id = payload["peer_id"]
        self.index.set_peer(peer_id, payload.get("peer_secret"))
        log.info("узел зарегистрирован: %s", peer_id)
        return peer_id

    def _snapshot(self, shares: list[dict]) -> str:
        payload = json.dumps(sorted(share["hash"] for share in shares), ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def heartbeat(self) -> None:
        """Полный список уходит только при изменении: дешёвый пульс — пустой запрос.

        Гнать 10 000 шар каждые 20 секунд — это ~500 вставок в секунду на 1 vCPU.
        """
        peer_id = self.ensure_peer()
        shares = self.index.shares()
        snapshot = self._snapshot(shares)
        full = snapshot != self._last_snapshot

        try:
            self.client.have(
                peer_id,
                self.index.peer_secret or "",
                shares if full else [],
                self.settings.public_endpoint,
                full=full,
                tunnel_url=self.settings.tunnel_url,
                tunnel_port=self.settings.tunnel_port,
            )
            self._last_snapshot = snapshot
        except VpsError as exc:
            log.warning("пульс не прошёл: %s", exc)
            if "secret" in str(exc).lower() or "unknown peer" in str(exc).lower():
                # Сервер пересоздали или секрет отозван — регистрируемся заново.
                self.index.set_peer("", None)
                self._last_snapshot = None

    # --- P2P: раздача и приём ---

    def start_rtc(self) -> None:
        """Поднимает WebRTC-раздатчик: он слушает сигналинг и отдаёт файлы пирам.

        Медиа идёт напрямую, сервер только передаёт offer/answer/ice. Если aiortc
        не установлен или P2P выключен флагом — работаем по старой схеме.
        """
        if not self.settings.p2p:
            log.info("P2P выключен: DMU_P2P=0")
            return
        if not rtc.aiortc_available():
            log.warning("P2P выключен: aiortc не установлен (worker/requirements.txt)")
            return
        if not self.index.peer_id or not self.index.peer_secret:
            log.warning("P2P выключен: узел не зарегистрирован")
            return

        sender = rtc.RtcSender(
            self.client,
            self.index.peer_id,
            self.index.peer_secret,
            self.index,
            serve_limit=self.settings.peer_fetch_limit,
            upload_limit_kbps=self.settings.upload_limit_kbps,
        )

        def runner() -> None:
            try:
                asyncio.run(sender.run())
            except Exception:  # noqa: BLE001 — раздатчик не должен ронять воркер
                log.exception("P2P-раздатчик упал")

        self._rtc_thread = threading.Thread(
            target=runner, daemon=True, name="dmu-rtc-sender"
        )
        self._rtc_thread.start()
        log.info("P2P-раздатчик запущен")

    def try_peer_download(self, track_id: str) -> tuple[Path, str, int, str, str] | None:
        """Пробует собрать трек из кусков у пиров.

        None — пиров не хватает, P2P не сложился или файл не сошёлся по хешу.
        В этом случае воркер идёт в источник, как раньше.
        Возвращает (путь, sha256, размер, суффикс, content-type).
        """
        if not self.settings.p2p or not rtc.aiortc_available():
            return None
        if not self.index.peer_id or not self.index.peer_secret:
            return None

        try:
            info = self.client.availability(track_id)
        except VpsError as exc:
            log.warning("не смог узнать доступность %s: %s", track_id, exc)
            return None

        if info.get("source") != "peers":
            return None

        blob_hash = info.get("hash")
        peers = info.get("peer_ids") or []
        total_size = info.get("size")
        if not blob_hash or not peers or not total_size:
            return None

        suffix = (info.get("suffix") or "mp3").lstrip(".").lower()
        temp_dir = self.settings.state_dir / "tmp"
        temp_dir.mkdir(parents=True, exist_ok=True)
        destination = temp_dir / f"{track_id}.{suffix}"

        try:
            # Один вызов на трек: внутри свой план, лимит на пира и sha256 всего файла.
            produced = rtc.fetch_blob_swarm(
                self.client,
                self.index.peer_id,
                self.index.peer_secret,
                blob_hash,
                peers,
                int(total_size),
                destination,
                limit_bytes=self.settings.peer_fetch_limit,
                parallel=self.settings.peer_parallel,
            )
        except Exception as exc:  # noqa: BLE001 — любой сбой P2P уводит в источник
            log.warning("рой не сложился для %s: %s", track_id, exc)
            return None

        if produced is None:
            log.info("пиров не хватило на %s: качаем из источника", track_id)
            return None

        log.info(
            "собрано из %d пиров: %s (%d байт)",
            len(peers),
            produced,
            produced.stat().st_size,
        )
        return (
            produced,
            blob_hash,
            produced.stat().st_size,
            suffix,
            resolver.CONTENT_TYPES.get(suffix, "application/octet-stream"),
        )

    # --- задания ---

    def claim_and_run(self) -> bool:
        """Одно задание. False — очередь пуста."""
        try:
            job = self.client.next_job()
        except VpsError as exc:
            log.warning("не смог получить задание: %s", exc)
            return False
        if not job:
            return False

        log.info("задание %s: %s", job["id"], job["payload"].get("title"))
        try:
            result = self.process(job["payload"])
        except Exception as exc:  # noqa: BLE001 — любое падение это отчёт, а не смерть воркера
            log.exception("задание %s провалено", job["id"])
            self._report(job["id"], {"state": "failed", "error": str(exc)[:300]})
            return True

        self._report(job["id"], result)
        return True

    def _report(self, job_id: int, result: dict) -> None:
        try:
            self.client.finish_job(job_id, **result)
        except VpsError as exc:
            log.error("не смог отчитаться по заданию %s: %s", job_id, exc)

    def process(self, payload: dict) -> dict:
        track_id = payload.get("track_id")
        if not track_id:
            raise ValueError("в задании нет track_id")

        artist = payload.get("artist") or ""
        title = payload.get("title") or ""
        duration = payload.get("duration")

        # Порядок выдачи: пиры → источник. Файл от пира уже с тегами и проверен по sha256.
        source_meta = None
        peer = self.try_peer_download(track_id)
        if peer is not None:
            produced, sha256, size, suffix, content_type = peer
            provider, ref = "peer", None
            log.info("трек взят у пира: %s", produced)
        else:
            candidate = resolver.search(
                artist,
                title,
                expected_duration=duration,
                ffmpeg_dir=self.settings.ffmpeg_dir,
                hitmo_mirrors=self.settings.hitmo_mirrors,
            )
            if candidate is None:
                raise RuntimeError("ни один источник не нашёл подходящую версию")

            log.info(
                "выбран источник %s: %s (%s)", candidate.source, candidate.title, candidate.url
            )
            temp = self.settings.state_dir / "tmp" / f"{track_id}.mp3"
            produced, suffix, content_type = resolver.download_track(
                candidate, temp, ffmpeg_dir=self.settings.ffmpeg_dir
            )
            provider, ref = candidate.source, candidate.url
            source_meta = candidate.meta

            # Теги и хеш считаем на временном файле, и только потом переносим на место:
            # падение посередине не должно уничтожить уже существующую копию.
            if suffix == "mp3":
                library.write_tags(
                    produced, title=title, artist=artist, album=payload.get("album"), track_no=1
                )

            sha256 = library.file_sha256(produced)
            size = produced.stat().st_size

        target = library.target_path(
            self.settings.library,
            artist,
            payload.get("album"),
            1,
            title,
            suffix,
        )

        library.atomic_move(produced, target)
        self.index.add(track_id, target, sha256, size, suffix, duration)
        log.info("готово: %s (%s байт, %s…)", target, size, sha256[:12])

        return {
            "state": "done",
            "provider": provider,
            "ref": ref,
            "path": str(target),
            "size": size,
            "suffix": suffix,
            "content_type": content_type,
            "bitrate": 320 if suffix == "mp3" else None,
            "duration": duration,
            "sha256": sha256,
            "source_meta": source_meta,
        }

    # --- цикл ---

    def loop(self) -> None:
        self.ensure_peer()
        self.start_rtc()
        while True:
            self.heartbeat()
            while self.claim_and_run():
                pass
            time.sleep(self.settings.poll_seconds)


def serve(worker: Worker) -> None:
    app = build_app(worker.index, worker.settings.library, worker.index.peer_id)
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=worker.settings.port,
        log_level="warning",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="DMU worker")
    parser.add_argument("--once", action="store_true", help="один проход по очереди и выход")
    parser.add_argument("--serve", action="store_true", help="только отдавать файлы")
    args = parser.parse_args()

    settings = load_settings()
    if not settings.password:
        print("нужен DMU_PASSWORD (пароль DMU)", file=sys.stderr)
        return 2

    worker = Worker(settings)

    if args.serve:
        serve(worker)
        return 0

    if args.once:
        worker.ensure_peer()
        worker.heartbeat()
        processed = 0
        while worker.claim_and_run():
            processed += 1
        print(f"обработано заданий: {processed}")
        return 0

    threading.Thread(target=serve, args=(worker,), daemon=True).start()
    worker.loop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
