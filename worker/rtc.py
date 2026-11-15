"""P2P-транспорт WebRTC: сервер только сигналит, файл идёт напрямую пир→пир.

Это распределённая торрент-сеть, а не «скачать у одного соседа». Один трек
собирается из кусков от многих пиров, и с каждого пира берётся не больше
`PEER_FETCH_LIMIT` байт: ноутбук не должен превращаться в единственный источник
и сажать батарею. Пока пиров мало и их суммарной ёмкости не хватает на файл,
P2P не начинается — воркер идёт в обычный источник.

Схема одна на все клиенты (ПК, Android):
    1. качающий строит план: файл → чанки → пиры, не больше лимита на пира;
    2. на каждого пира — одна сессия (RTCPeerConnection), не больше
       `PEER_PARALLEL` одновременно;
    3. качающий шлёт по DataChannel `{"op":"get","hash":…,"offset":N,"length":M}`;
    4. держатель отвечает `{"op":"meta","found":true,"size":…,"offset":…,"length":…}`,
       затем бинарными чанками и `{"op":"done"}`;
    5. куски пишутся по offset в один временный файл; в конце проверяются размер и
       sha256 всего файла, и только потом `os.replace` на место.

Сервер не видит ни байта аудио. aiortc импортируется лениво: без него воркер
продолжает работать по схеме «только источник».
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

log = logging.getLogger("dmu.rtc")

# Файловый чанк планировщика: единица раздачи одному пиру.
CHUNK_SIZE = 64 * 1024
# SCTP-сообщение не должно превышать 64 КБ: 16 КБ даёт запас и плавную отдачу.
WIRE_CHUNK_SIZE = 16 * 1024
BUFFER_LIMIT = 1 << 20  # 1 МБ в буфере DataChannel — выше ждём, не заливаем
SIGNAL_POLL_SECONDS = 1.0
TRANSFER_TIMEOUT_SECONDS = 300
RANGE_TIMEOUT_SECONDS = 60

# Сколько байт максимум берём с одного пира на один трек (0.1 МБ).
PEER_FETCH_LIMIT = 102400
# Сколько соединений держим одновременно. Пятьдесят сессий — это не рой, это флуд.
PEER_PARALLEL = 3
# Больше одной повторной попытки смысла нет: пир либо жив, либо ушёл в источник.
SWARM_ATTEMPTS = 2
# Держатель тоже не должен плодить сессии: 8 одновременных качающих — уже много.
MAX_SESSIONS = 8


def _require_aiortc():
    try:
        import aiortc
    except ImportError as exc:  # pragma: no cover — зависит от окружения
        raise RuntimeError(
            "нужен aiortc: pip install -r worker/requirements.txt"
        ) from exc
    return aiortc


# --- протокол поверх DataChannel (чистые функции, тестируются без aiortc) ---


def new_session_id() -> str:
    return uuid.uuid4().hex


def encode_get(blob_hash: str, offset: int, length: int) -> str:
    """Запрос диапазона файла. Держатель сам урежет его по размеру и лимиту."""
    return json.dumps(
        {"op": "get", "hash": blob_hash, "offset": int(offset), "length": int(length)}
    )


def encode_meta(found: bool, size: int = 0, offset: int = 0, length: int = 0) -> str:
    """Ответ на `get`: сколько на самом деле отдаём и с какого места."""
    return json.dumps(
        {
            "op": "meta",
            "found": bool(found),
            "size": int(size),
            "offset": int(offset),
            "length": int(length),
        }
    )


def encode_done() -> str:
    return json.dumps({"op": "done"})


def encode_error(message: str) -> str:
    return json.dumps({"op": "error", "message": message})


def decode_message(raw: Any) -> dict | None:
    """str → dict команды; bytes и мусор → None (это чанк данных или шум)."""
    if isinstance(raw, bytes):
        return None
    if not isinstance(raw, str):
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


@dataclass(frozen=True)
class RangeRequest:
    """Что качающий просит у держателя."""

    blob_hash: str
    offset: int
    length: int


@dataclass(frozen=True)
class MetaInfo:
    """Что держатель ответил на `get`."""

    found: bool
    size: int
    offset: int
    length: int


def _is_int(value: Any) -> bool:
    # bool — подкласс int, а `true` вместо длины это ошибка протокола, не число.
    return isinstance(value, int) and not isinstance(value, bool)


def decode_get(message: dict | None) -> RangeRequest | None:
    """Валидирует `get`. Кривой запрос → None, а не запрос «на всё»."""
    if not message or message.get("op") != "get":
        return None
    blob_hash = message.get("hash")
    offset = message.get("offset")
    length = message.get("length")
    if not isinstance(blob_hash, str) or not blob_hash:
        return None
    if not _is_int(offset) or offset < 0:
        return None
    if not _is_int(length) or length <= 0:
        return None
    return RangeRequest(blob_hash, offset, length)


def decode_meta(message: dict | None) -> MetaInfo | None:
    if not message or message.get("op") != "meta":
        return None
    found = message.get("found")
    size = message.get("size", 0)
    offset = message.get("offset", 0)
    length = message.get("length", 0)
    if not isinstance(found, bool):
        return None
    if not _is_int(size) or size < 0:
        return None
    if not _is_int(offset) or offset < 0:
        return None
    if not _is_int(length) or length < 0:
        return None
    return MetaInfo(found, size, offset, length)


def iter_file_chunks(path: Path, chunk_size: int = CHUNK_SIZE) -> Iterator[bytes]:
    with path.open("rb") as handle:
        while block := handle.read(chunk_size):
            yield block


def iter_range_chunks(
    path: Path, offset: int, length: int, chunk_size: int = WIRE_CHUNK_SIZE
) -> Iterator[bytes]:
    """Ровно `length` байт с `offset`, кусками по `chunk_size`."""
    if length <= 0 or chunk_size <= 0:
        return
    remaining = length
    with path.open("rb") as handle:
        handle.seek(offset)
        while remaining > 0:
            block = handle.read(min(chunk_size, remaining))
            if not block:
                return
            remaining -= len(block)
            yield block


def file_sha256(path: Path, chunk_size: int = CHUNK_SIZE) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(chunk_size):
            digest.update(block)
    return digest.hexdigest()


# --- планировщик роя (чистые функции, тестируются без aiortc) ---


@dataclass(frozen=True)
class RangeAssignment:
    """Кусок файла, закреплённый за конкретным пиром."""

    peer_id: str
    offset: int
    length: int


@dataclass(frozen=True)
class SwarmPlan:
    """Раскладка: кто какой диапазон отдаёт. Пустой план = покрывать нечего."""

    ranges: tuple[RangeAssignment, ...]
    requested: int

    @property
    def covered(self) -> int:
        return sum(item.length for item in self.ranges)

    def covers(self) -> bool:
        return self.covered == self.requested

    def peer_totals(self) -> dict[str, int]:
        totals: dict[str, int] = {}
        for item in self.ranges:
            totals[item.peer_id] = totals.get(item.peer_id, 0) + item.length
        return totals

    def by_peer(self) -> dict[str, list[RangeAssignment]]:
        """Группы по пиру: одна сессия на пира, а не на каждый чанк."""
        groups: dict[str, list[RangeAssignment]] = {}
        for item in self.ranges:
            groups.setdefault(item.peer_id, []).append(item)
        return groups

    def covered_ranges(self) -> list[tuple[int, int]]:
        return [(item.offset, item.length) for item in self.ranges]


def split_range(offset: int, length: int, chunk_size: int = CHUNK_SIZE) -> list[tuple[int, int]]:
    """Делит диапазон на чанки. Последний может быть короче."""
    if length <= 0 or chunk_size <= 0:
        return []
    pieces: list[tuple[int, int]] = []
    position = offset
    remaining = length
    while remaining > 0:
        take = min(chunk_size, remaining)
        pieces.append((position, take))
        position += take
        remaining -= take
    return pieces


def chunk_ranges(total_size: int, chunk_size: int = CHUNK_SIZE) -> list[tuple[int, int]]:
    return split_range(0, total_size, chunk_size)


def peer_capacity(peer_count: int, limit_bytes: int = PEER_FETCH_LIMIT) -> int:
    """Сколько байт могут отдать пиры вместе, если каждый не больше лимита."""
    if peer_count <= 0 or limit_bytes <= 0:
        return 0
    return peer_count * limit_bytes


def plan_ranges(
    ranges: Sequence[tuple[int, int]],
    peers: Sequence[str],
    limit_bytes: int = PEER_FETCH_LIMIT,
    chunk_size: int = CHUNK_SIZE,
) -> SwarmPlan | None:
    """Раскладывает диапазоны по пирам по кругу, не превышая лимит на пира.

    None — суммарной ёмкости пиров не хватает. Это не ошибка, а решение:
    пока пиров мало, качаем с источника.
    """
    order = [peer for peer in dict.fromkeys(peers) if peer]
    requested = sum(length for _, length in ranges)
    if requested <= 0:
        return SwarmPlan((), 0)
    if not order or limit_bytes <= 0:
        return None
    if peer_capacity(len(order), limit_bytes) < requested:
        return None

    left = {peer: limit_bytes for peer in order}
    cursor = 0
    assignments: list[RangeAssignment] = []

    for gap_offset, gap_length in ranges:
        for offset, length in split_range(gap_offset, gap_length, chunk_size):
            position = offset
            remaining = length
            while remaining > 0:
                peer = None
                for step in range(len(order)):
                    candidate = order[(cursor + step) % len(order)]
                    if left[candidate] > 0:
                        peer = candidate
                        cursor = (cursor + step + 1) % len(order)
                        break
                if peer is None:  # ёмкость кончилась посреди раскладки
                    return None
                take = min(remaining, left[peer])
                assignments.append(RangeAssignment(peer, position, take))
                left[peer] -= take
                position += take
                remaining -= take

    plan = SwarmPlan(tuple(assignments), requested)
    return plan if plan.covers() else None


def plan_swarm(
    total_size: int,
    peers: Sequence[str],
    limit_bytes: int = PEER_FETCH_LIMIT,
    chunk_size: int = CHUNK_SIZE,
) -> SwarmPlan | None:
    """План на весь файл. None — пиров не хватает, P2P не начинаем."""
    return plan_ranges([(0, total_size)], peers, limit_bytes, chunk_size)


def missing_ranges(
    covered: Iterable[tuple[int, int]], total_size: int
) -> list[tuple[int, int]]:
    """Какие куски файла ещё не закрыты. Порядок прихода не важен, пересечения ок."""
    if total_size <= 0:
        return []
    spans: list[tuple[int, int]] = []
    for offset, length in covered:
        if length <= 0:
            continue
        low = max(0, offset)
        high = min(total_size, offset + length)
        if low < high:
            spans.append((low, high))

    spans.sort()
    gaps: list[tuple[int, int]] = []
    position = 0
    for low, high in spans:
        if low > position:
            gaps.append((position, low - position))
        position = max(position, high)
    if position < total_size:
        gaps.append((position, total_size - position))
    return gaps


class PartWriter:
    """Пишет куски файла по абсолютному offset и помнит покрытие.

    Файл создаётся сразу нужного размера (разреженный), поэтому размер известен
    всегда, а порядок прихода кусков неважен. Один writers — один трек.
    """

    def __init__(self, path: Path, total_size: int) -> None:
        self.path = path
        self.total_size = total_size
        self._ranges: list[tuple[int, int]] = []
        path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = path.open("w+b")
        self._handle.truncate(total_size)

    def write(self, offset: int, data: bytes) -> None:
        if offset < 0 or offset + len(data) > self.total_size:
            raise ValueError("кусок выходит за границы файла")
        if not data:
            return
        self._handle.seek(offset)
        self._handle.write(data)
        self._ranges.append((offset, len(data)))

    def flush(self) -> None:
        self._handle.flush()

    def received_ranges(self) -> list[tuple[int, int]]:
        return list(self._ranges)

    def missing(self) -> list[tuple[int, int]]:
        return missing_ranges(self._ranges, self.total_size)

    def close(self) -> None:
        if not self._handle.closed:
            self._handle.flush()
            self._handle.close()

    def __enter__(self) -> "PartWriter":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()


def throttle_delay(elapsed: float, sent: int, kbps: int) -> float:
    """Сколько ещё спать, чтобы уложиться в `kbps` КБ/с. 0 — лимита нет или не догнали."""
    if kbps <= 0:
        return 0.0
    rate = kbps * 1024.0
    allowed = rate * max(0.0, elapsed)
    return max(0.0, (sent - allowed) / rate)


class RateLimiter:
    """Троттлинг отдачи: на ПК лимита нет, на Android — весь смысл батареи."""

    def __init__(self, kbps: int = 0, clock: Any = None) -> None:
        self.kbps = max(0, int(kbps))
        self._clock = clock  # для тестов; по умолчанию loop.time()
        self._start: float | None = None
        self._sent = 0

    def _now(self) -> float:
        if self._clock is not None:
            return float(self._clock())
        return asyncio.get_running_loop().time()

    async def pace(self, nbytes: int) -> None:
        if self.kbps <= 0 or nbytes <= 0:
            return
        if self._start is None:
            self._start = self._now()
        self._sent += nbytes
        delay = throttle_delay(self._now() - self._start, self._sent, self.kbps)
        if delay > 0:
            await asyncio.sleep(delay)


# --- aiortc: обязательные объекты ---


def _candidate_from_dict(data: dict) -> Any:
    from aiortc.sdp import candidate_from_sdp

    candidate = candidate_from_sdp(data["candidate"])
    candidate.sdpMid = data.get("sdpMid")
    candidate.sdpMLineIndex = data.get("sdpMLineIndex")
    return candidate


async def _wait_for_buffer(channel: Any, limit: int = BUFFER_LIMIT) -> None:
    while channel.bufferedAmount > limit:
        await asyncio.sleep(0.01)


async def _close_pc(pc: Any, timeout: float = 5.0) -> None:
    """Закрывает соединение, не веря в вежливый SCTP-shutdown.

    aiortc на `close()` ждёт, пока вторая сторона подтвердит закрытие. Если пир
    уже ушёл (или просто молчит), ожидание не заканчивается никогда: рой встаёт
    на ровном месте. Нам нужен факт освобождения ресурсов, а не рукопожатие.
    """
    try:
        await asyncio.wait_for(pc.close(), timeout)
    except Exception as exc:  # noqa: BLE001 — закрытие не должно ронять обмен
        log.debug("соединение закрылось не сразу: %r", exc)


async def _wait_for_gathering(pc: Any, timeout: float = 5.0) -> None:
    """Ждёт ICE gathering и отдаёт полный SDP с кандидатами (non-trickle).

    aiortc 1.16 не эмитит `icecandidate`, а встраивает кандидатов в
    `localDescription.sdp` после завершения сбора. Отправлять SDP раньше —
    значит отправить его без адресов, и соединение не установится.
    """
    if pc.iceGatheringState == "complete":
        return

    ready = asyncio.Event()

    @pc.on("icegatheringstatechange")
    def on_state() -> None:
        if pc.iceGatheringState == "complete":
            ready.set()

    # Событие могло проскочить между первой проверкой и подпиской.
    if pc.iceGatheringState == "complete":
        return

    try:
        await asyncio.wait_for(ready.wait(), timeout)
    except asyncio.TimeoutError:
        log.warning("ICE gathering не завершился за %.1f с", timeout)


# --- держатель файла (ПК, Android на зарядке) ---


class _ServeConnection:
    """Одно соединение с качающим: отвечает на range-запросы по очереди.

    Лимит отдачи считается на соединение: один качающий не выберет больше
    `serve_limit` байт, даже если попросит файл целиком.
    """

    def __init__(self, sender: "RtcSender", channel: Any) -> None:
        self._sender = sender
        self._channel = channel
        self.served = 0
        self._lock = asyncio.Lock()

    async def handle(self, raw: Any) -> None:
        request = decode_get(decode_message(raw))
        if request is None:
            return
        async with self._lock:
            await self.serve(request)

    async def serve(self, request: RangeRequest) -> None:
        sender = self._sender
        path = sender.index.path_for_hash(request.blob_hash)
        if path is None or not path.is_file():
            log.info("держатель: файла %s… нет", request.blob_hash[:12])
            self._channel.send(encode_meta(False))
            return

        size = path.stat().st_size
        allowance = max(0, sender.serve_limit - self.served)
        granted = min(request.length, max(0, size - request.offset), allowance)
        log.info(
            "держатель %s: отдаю %d байт с %d (просили %d, остаток лимита %d)",
            sender.peer_id[-4:],
            granted,
            request.offset,
            request.length,
            allowance,
        )
        # Не отдаём больше запрошенного: ответ несёт ровно тот диапазон, что уйдёт.
        self._channel.send(encode_meta(True, size, request.offset, granted))
        if granted <= 0:
            self._channel.send(encode_done())
            return

        sent = 0
        try:
            for block in iter_range_chunks(path, request.offset, granted):
                await _wait_for_buffer(self._channel)
                self._channel.send(block)
                sent += len(block)
                await sender.limiter.pace(len(block))
            self._channel.send(encode_done())
        except Exception as exc:  # noqa: BLE001 — обрыв на полпути это отчёт, а не крах
            log.warning("отдача диапазона прервалась: %s", exc)
            try:
                self._channel.send(encode_error("transfer failed"))
            except Exception:  # noqa: BLE001
                pass
        finally:
            self.served += sent
            sender.bytes_served += sent


class RtcSender:
    """Слушает сигналинг и отдаёт диапазоны файлов по DataChannel.

    Одна сессия — один RTCPeerConnection. Их может быть несколько: два
    качающих одновременно не должны мешать друг другу.
    """

    def __init__(
        self,
        client: Any,
        peer_id: str,
        peer_secret: str,
        index: Any,
        poll_seconds: float = SIGNAL_POLL_SECONDS,
        serve_limit: int = PEER_FETCH_LIMIT,
        upload_limit_kbps: int = 0,
    ) -> None:
        self.client = client
        self.peer_id = peer_id
        self.peer_secret = peer_secret
        self.index = index
        self.poll_seconds = poll_seconds
        self.serve_limit = serve_limit
        self.limiter = RateLimiter(upload_limit_kbps)
        self.bytes_served = 0
        self._rtc = _require_aiortc()
        self._sessions: dict[str, Any] = {}
        self._stopped = False

    async def run(self) -> None:
        while not self._stopped:
            try:
                signals = await asyncio.to_thread(
                    self.client.rtc_poll, self.peer_id, self.peer_secret
                )
            except Exception as exc:  # noqa: BLE001 — сеть может отвалиться
                log.warning("сигналинг недоступен: %s", exc)
                signals = []

            for signal in signals:
                try:
                    await self._handle(signal)
                except Exception:  # noqa: BLE001 — один кривой сигнал не должен ронять цикл
                    log.exception("не смог обработать сигнал %s", signal.get("kind"))

            await asyncio.sleep(self.poll_seconds)

    async def stop(self) -> None:
        self._stopped = True
        for pc in list(self._sessions.values()):
            await _close_pc(pc)
        self._sessions.clear()

    async def _handle(self, signal: dict) -> None:
        kind = signal.get("kind")
        if kind == "offer":
            await self._accept_offer(signal)
        elif kind == "ice":
            pc = self._sessions.get(signal["session_id"])
            if pc is not None:
                await pc.addIceCandidate(_candidate_from_dict(signal["payload"]))
        elif kind == "bye":
            pc = self._sessions.pop(signal["session_id"], None)
            if pc is not None:
                await _close_pc(pc)

    async def _accept_offer(self, signal: dict) -> None:
        if len(self._sessions) >= MAX_SESSIONS:
            log.warning("держатель: %d сессий уже открыто, offer отклонён", len(self._sessions))
            return

        pc = self._rtc.RTCPeerConnection()
        self._sessions[signal["session_id"]] = pc

        @pc.on("connectionstatechange")
        def on_statechange() -> None:
            log.info("держатель: соединение %s", pc.connectionState)
            if pc.connectionState in ("failed", "closed"):
                self._sessions.pop(signal["session_id"], None)

        @pc.on("datachannel")
        def on_datachannel(channel: Any) -> None:
            log.info("держатель: открыт DataChannel")
            connection = _ServeConnection(self, channel)
            channel.on(
                "message",
                lambda message: asyncio.create_task(connection.handle(message)),
            )

        await pc.setRemoteDescription(
            self._rtc.RTCSessionDescription(sdp=signal["payload"]["sdp"], type="offer")
        )
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        # Non-trickle: отправляем answer вместе с уже собранными кандидатами.
        await _wait_for_gathering(pc)

        await asyncio.to_thread(
            self.client.rtc_signal,
            self.peer_id,
            self.peer_secret,
            session_id=signal["session_id"],
            to_peer=signal["from_peer"],
            kind="answer",
            payload={"sdp": pc.localDescription.sdp, "type": "answer"},
        )


# --- качающий (ПК, телефон) ---


class _TransferError(RuntimeError):
    """Сессия не сложилась: пир молчит, отдал не то или отвалился."""


class _SignalHub:
    """Один опрос сигналинга на узел, раздача по session_id.

    Параллельные сессии не могут поллить инбокс сами: `/api/rtc/poll` помечает
    сигналы доставленными, и первая же сессия выгребла бы answer соседа.
    """

    def __init__(
        self,
        client: Any,
        peer_id: str,
        peer_secret: str,
        poll_seconds: float = 0.5,
    ) -> None:
        self.client = client
        self.peer_id = peer_id
        self.peer_secret = peer_secret
        self.poll_seconds = poll_seconds
        self._routes: dict[str, asyncio.Queue] = {}
        self._task: asyncio.Task | None = None
        self._stopped = False

    def register(self, session_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        self._routes[session_id] = queue
        return queue

    def unregister(self, session_id: str) -> None:
        self._routes.pop(session_id, None)

    def dispatch(self, signal: dict) -> bool:
        """Отдаёт сигнал сессии по session_id. Чужой/битый — выбрасываем."""
        queue = self._routes.get(signal.get("session_id"))
        if queue is None:
            return False
        queue.put_nowait(signal)
        return True

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while not self._stopped:
            try:
                signals = await asyncio.to_thread(
                    self.client.rtc_poll, self.peer_id, self.peer_secret
                )
            except Exception as exc:  # noqa: BLE001 — сеть может отвалиться
                log.warning("сигналинг недоступен во время передачи: %s", exc)
                signals = []
            for signal in signals:
                if not self.dispatch(signal):
                    log.debug("сигнал для чужой сессии: %s", signal.get("session_id"))
            await asyncio.sleep(self.poll_seconds)

    async def stop(self) -> None:
        self._stopped = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 — цикл уже сломался, это не наша беда
                log.debug("опрос сигналинга завершился с ошибкой")


class _RangeSession:
    """Одно соединение с пиром: открыть канал и вытянуть свои диапазоны.

    Одна сессия — один пир, но много диапазонов: 50 соединений на трек не нужны.
    """

    def __init__(
        self,
        rtc: Any,
        hub: _SignalHub,
        remote_peer: str,
        blob_hash: str,
        writer: PartWriter,
    ) -> None:
        self._rtc = rtc
        self._hub = hub
        self._remote_peer = remote_peer
        self._blob_hash = blob_hash
        self._writer = writer
        self._session_id = new_session_id()
        self._pc: Any = None
        self._channel: Any = None
        self._queue: asyncio.Queue | None = None
        self._opened = asyncio.Event()
        self._request: RangeAssignment | None = None
        self._granted = 0
        self._received = 0
        self._error: str | None = None
        self._done: asyncio.Event | None = None

    async def open(self, deadline: float) -> None:
        loop = asyncio.get_running_loop()
        pc = self._rtc.RTCPeerConnection()
        self._pc = pc
        channel = pc.createDataChannel("dmu", ordered=True)
        self._channel = channel
        self._queue = self._hub.register(self._session_id)

        @channel.on("open")
        def on_open() -> None:
            log.info("качающий: DataChannel открыт (%s…)", self._session_id[:8])
            self._opened.set()

        @channel.on("message")
        def on_message(message: Any) -> None:
            self._on_message(message)

        @pc.on("connectionstatechange")
        def on_statechange() -> None:
            log.info("качающий: соединение %s", pc.connectionState)

        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        # Non-trickle: offer уходит сразу с кандидатами, отдельные ice не нужны.
        await _wait_for_gathering(pc)
        await asyncio.to_thread(
            self._hub.client.rtc_signal,
            self._hub.peer_id,
            self._hub.peer_secret,
            session_id=self._session_id,
            to_peer=self._remote_peer,
            kind="offer",
            payload={"sdp": pc.localDescription.sdp, "type": "offer"},
        )

        remote_ready = False
        pending_ice: list[Any] = []
        while not self._opened.is_set():
            if loop.time() > deadline:
                raise _TransferError("таймаут установки соединения")
            signal = await self._next_signal(deadline)
            if signal is None:
                continue
            kind = signal.get("kind")
            if kind == "answer":
                await pc.setRemoteDescription(
                    self._rtc.RTCSessionDescription(
                        sdp=signal["payload"]["sdp"], type="answer"
                    )
                )
                remote_ready = True
                for candidate in pending_ice:
                    await pc.addIceCandidate(candidate)
                pending_ice.clear()
            elif kind == "ice":
                candidate = _candidate_from_dict(signal["payload"])
                if remote_ready:
                    await pc.addIceCandidate(candidate)
                else:
                    pending_ice.append(candidate)
            elif kind == "bye":
                raise _TransferError("пир закрыл соединение")

    async def _next_signal(self, deadline: float) -> dict | None:
        queue = self._queue
        if queue is None:
            return None
        loop = asyncio.get_running_loop()
        timeout = deadline - loop.time()
        if timeout <= 0:
            return None
        try:
            return await asyncio.wait_for(queue.get(), min(timeout, 1.0))
        except asyncio.TimeoutError:
            return None

    async def fetch(self, assignment: RangeAssignment, deadline: float) -> bool:
        loop = asyncio.get_running_loop()
        channel = self._channel
        if channel is None or channel.readyState != "open":
            log.warning("качающий: канал %s не открыт", self._session_id[:8])
            return False

        self._request = assignment
        self._granted = 0
        self._received = 0
        self._error = None
        self._done = asyncio.Event()
        channel.send(encode_get(self._blob_hash, assignment.offset, assignment.length))

        timeout = min(RANGE_TIMEOUT_SECONDS, max(0.1, deadline - loop.time()))
        try:
            await asyncio.wait_for(self._done.wait(), timeout)
        except asyncio.TimeoutError:
            self._error = "таймаут диапазона"

        if self._error:
            log.warning(
                "качающий: диапазон %d+%d у %s не взят: %s",
                assignment.offset,
                assignment.length,
                self._remote_peer[-4:],
                self._error,
            )
            return False
        if self._received != assignment.length:
            log.warning(
                "качающий: получили %d вместо %d байт (offset %d, %s)",
                self._received,
                assignment.length,
                assignment.offset,
                self._remote_peer[-4:],
            )
            return False
        log.info(
            "качающий: взял %d байт с %d у %s",
            self._received,
            assignment.offset,
            self._remote_peer[-4:],
        )
        return True

    def _fail(self, message: str) -> None:
        if self._error is None:
            self._error = message
        if self._done is not None:
            self._done.set()

    def _on_message(self, message: Any) -> None:
        if isinstance(message, bytes):
            self._on_bytes(message)
            return
        command = decode_message(message)
        if not command:
            return
        op = command.get("op")
        if op == "meta":
            self._on_meta(command)
        elif op == "done":
            if self._done is not None:
                self._done.set()
        elif op == "error":
            self._fail(command.get("message") or "пир вернул ошибку")

    def _on_meta(self, command: dict) -> None:
        meta = decode_meta(command)
        if meta is None:
            self._fail("кривая meta")
            return
        if not meta.found:
            self._fail("пир не нашёл файл")
            return
        request = self._request
        if request is None:
            return
        if meta.size != self._writer.total_size:
            self._fail(f"размер у пира другой: {meta.size}")
            return
        if meta.offset != request.offset:
            self._fail("пир отдал не тот диапазон")
            return
        if meta.length > request.length:
            self._fail("пир предложил больше запрошенного")
            return
        if meta.length == 0:
            self._fail("пир не может отдать диапазон")
            return
        self._granted = meta.length

    def _on_bytes(self, chunk: bytes) -> None:
        request = self._request
        if request is None or self._granted <= 0:
            # Данные без валидной meta некуда писать — молча не принимаем.
            return
        if self._received + len(chunk) > self._granted:
            self._fail("пир отдал больше обещанного")
            return
        try:
            self._writer.write(request.offset + self._received, chunk)
        except (OSError, ValueError) as exc:
            self._fail(f"не смог записать кусок: {exc}")
            return
        self._received += len(chunk)

    async def close(self) -> None:
        self._hub.unregister(self._session_id)
        if self._pc is not None:
            pc, self._pc = self._pc, None
            await _close_pc(pc)


async def _fetch_peer_group(
    rtc: Any,
    hub: _SignalHub,
    remote_peer: str,
    blob_hash: str,
    assignments: Sequence[RangeAssignment],
    writer: PartWriter,
    deadline: float,
) -> bool:
    session = _RangeSession(rtc, hub, remote_peer, blob_hash, writer)
    try:
        await session.open(deadline)
        for assignment in assignments:
            if not await session.fetch(assignment, deadline):
                return False
        return True
    except _TransferError as exc:
        log.warning("пир %s: %s", remote_peer, exc)
        return False
    except Exception as exc:  # noqa: BLE001 — один пир не должен ронять весь рой
        log.warning("пир %s сломался: %s", remote_peer, exc)
        return False
    finally:
        await session.close()


async def _fetch_blob_swarm(
    client: Any,
    peer_id: str,
    peer_secret: str,
    blob_hash: str,
    peers: Sequence[str],
    total_size: int,
    destination: Path,
    chunk_size: int = CHUNK_SIZE,
    limit_bytes: int = PEER_FETCH_LIMIT,
    parallel: int = PEER_PARALLEL,
    poll_seconds: float = 0.5,
    timeout: float = TRANSFER_TIMEOUT_SECONDS,
) -> Path | None:
    """Собирает файл из кусков от многих пиров. None — не вышло, иди в источник."""
    candidates = [peer for peer in dict.fromkeys(peers) if peer and peer != peer_id]
    plan = plan_swarm(total_size, candidates, limit_bytes, chunk_size)
    if plan is None:
        log.info(
            "P2P пропущен: %d пиров × %d байт не покрывают %d",
            len(candidates),
            limit_bytes,
            total_size,
        )
        return None

    log.info(
        "рой: %d байт, чанк %d, пиров %d, лимит %d на пира, параллельно %d",
        total_size,
        chunk_size,
        len(candidates),
        limit_bytes,
        max(1, parallel),
    )

    rtc = _require_aiortc()
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_suffix(destination.suffix + ".part")
    writer = PartWriter(part, total_size)
    hub = _SignalHub(client, peer_id, peer_secret, poll_seconds)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    failed: set[str] = set()
    semaphore = asyncio.Semaphore(max(1, parallel))

    try:
        await hub.start()
        for attempt in range(SWARM_ATTEMPTS):
            gaps = writer.missing()
            if not gaps:
                break
            alive = [peer for peer in candidates if peer not in failed]
            plan = plan_ranges(gaps, alive, limit_bytes, chunk_size)
            if plan is None:
                log.info(
                    "рой: живых пиров %d не хватает на остаток %d байт",
                    len(alive),
                    sum(length for _, length in gaps),
                )
                break
            async def run_group(peer: str, items: list[RangeAssignment]) -> None:
                async with semaphore:
                    ok = await _fetch_peer_group(
                        rtc, hub, peer, blob_hash, items, writer, deadline
                    )
                if not ok:
                    failed.add(peer)

            living = sum(length for _, length in gaps)
            if attempt:
                log.info("рой: повтор с %d пирами, осталось %d байт", len(alive), living)

            await asyncio.gather(
                *(run_group(peer, items) for peer, items in plan.by_peer().items())
            )

        writer.flush()
        gaps = writer.missing()
        if gaps:
            log.warning(
                "рой: файл не собран, не хватает %d байт",
                sum(length for _, length in gaps),
            )
            return None
    finally:
        await hub.stop()
        writer.close()

    if not part.is_file():
        return None
    if part.stat().st_size != total_size:
        log.warning("рой: размер собранного файла не совпал")
        part.unlink(missing_ok=True)
        return None
    if file_sha256(part) != blob_hash:
        log.warning("рой: sha256 собранного файла не совпал")
        part.unlink(missing_ok=True)
        return None

    part.replace(destination)
    return destination


def fetch_blob_swarm(
    client: Any,
    peer_id: str,
    peer_secret: str,
    blob_hash: str,
    peers: Sequence[str],
    total_size: int,
    destination: Path,
    **kwargs: Any,
) -> Path | None:
    """Синхронная обёртка для воркера: aiortc живёт в своём event loop."""
    return asyncio.run(
        _fetch_blob_swarm(
            client,
            peer_id,
            peer_secret,
            blob_hash,
            peers,
            total_size,
            destination,
            **kwargs,
        )
    )


def aiortc_available() -> bool:
    try:
        _require_aiortc()
    except RuntimeError:
        return False
    return True
