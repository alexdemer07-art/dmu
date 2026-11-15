"""P2P-рой: протокол диапазонов, планировщик, сборка из кусков, сигналинг.

aiortc в тестах не нужен: проверяем чистые функции, HTTP-обвязку сигналинга и
правило «пиров не хватает — идём в источник».
"""

from __future__ import annotations

import asyncio
import hashlib
import json

import httpx
import pytest

from worker import rtc
from worker.client import VpsClient


# --- протокол DataChannel ---


def test_get_message_round_trip():
    command = rtc.decode_message(rtc.encode_get("a" * 64, 4096, 65536))
    assert command == {"op": "get", "hash": "a" * 64, "offset": 4096, "length": 65536}
    assert rtc.decode_get(command) == rtc.RangeRequest("a" * 64, 4096, 65536)


def test_meta_found_and_missing():
    found = rtc.decode_message(rtc.encode_meta(True, 1000, 200, 300))
    missing = rtc.decode_message(rtc.encode_meta(False))
    assert found == {
        "op": "meta",
        "found": True,
        "size": 1000,
        "offset": 200,
        "length": 300,
    }
    assert missing == {"op": "meta", "found": False, "size": 0, "offset": 0, "length": 0}
    assert rtc.decode_meta(found) == rtc.MetaInfo(True, 1000, 200, 300)


def test_done_and_error():
    assert rtc.decode_message(rtc.encode_done()) == {"op": "done"}
    assert rtc.decode_message(rtc.encode_error("boom")) == {"op": "error", "message": "boom"}


def test_binary_chunks_are_not_commands():
    assert rtc.decode_message(b"\x00\x01audio") is None
    assert rtc.decode_get(rtc.decode_message(b"\x00\x01audio")) is None


def test_garbage_is_ignored():
    assert rtc.decode_message("not json") is None
    assert rtc.decode_message("[1, 2, 3]") is None
    assert rtc.decode_message(None) is None


@pytest.mark.parametrize(
    "message",
    [
        {"op": "get", "hash": "a" * 64},  # нет диапазона — больше не «весь файл»
        {"op": "get", "offset": 0, "length": 10},  # нет хеша
        {"op": "get", "hash": "", "offset": 0, "length": 10},
        {"op": "get", "hash": "a" * 64, "offset": -1, "length": 10},
        {"op": "get", "hash": "a" * 64, "offset": "0", "length": 10},
        {"op": "get", "hash": "a" * 64, "offset": 0, "length": 0},
        {"op": "get", "hash": "a" * 64, "offset": 0, "length": True},
        {"op": "put", "hash": "a" * 64, "offset": 0, "length": 10},
    ],
)
def test_decode_get_rejects_bad_requests(message):
    assert rtc.decode_get(message) is None


def test_decode_meta_rejects_garbage():
    assert rtc.decode_meta({"op": "meta"}) is None
    assert rtc.decode_meta({"op": "meta", "found": True, "size": -5}) is None
    assert rtc.decode_meta(rtc.decode_message(rtc.encode_done())) is None


# --- файлы ---


def test_iter_file_chunks_preserves_content(tmp_path):
    payload = b"0123456789" * 5000  # 50 000 байт
    path = tmp_path / "track.mp3"
    path.write_bytes(payload)

    chunks = list(rtc.iter_file_chunks(path, chunk_size=16 * 1024))
    assert b"".join(chunks) == payload
    assert all(len(chunk) <= 16 * 1024 for chunk in chunks)


def test_iter_range_chunks_gives_exactly_the_range(tmp_path):
    payload = bytes(range(256)) * 1000  # 256 000 байт
    path = tmp_path / "track.mp3"
    path.write_bytes(payload)

    pieces = list(rtc.iter_range_chunks(path, 70_000, 100_000))
    assert b"".join(pieces) == payload[70_000:170_000]
    assert all(len(piece) <= rtc.WIRE_CHUNK_SIZE for piece in pieces), "SCTP не любит большие кадры"
    assert sum(len(piece) for piece in pieces) == 100_000


def test_iter_range_chunks_stops_at_eof(tmp_path):
    path = tmp_path / "track.mp3"
    path.write_bytes(b"x" * 100)
    assert list(rtc.iter_range_chunks(path, 50, 500)) == [b"x" * 50]
    assert list(rtc.iter_range_chunks(path, 100, 10)) == []


def test_file_sha256_matches_hashlib(tmp_path):
    path = tmp_path / "track.mp3"
    path.write_bytes(b"audio-bytes")
    assert rtc.file_sha256(path) == hashlib.sha256(b"audio-bytes").hexdigest()


def test_session_id_is_url_safe():
    session = rtc.new_session_id()
    assert len(session) == 32
    assert all(char in "0123456789abcdef" for char in session)


# --- планировщик роя ---


def test_split_range_last_chunk_is_short():
    assert rtc.split_range(0, 200_000, 64 * 1024) == [
        (0, 65_536),
        (65_536, 65_536),
        (131_072, 65_536),
        (196_608, 3_392),
    ]
    assert rtc.split_range(10, 0) == []


def test_chunk_ranges_tile_the_file():
    pieces = rtc.chunk_ranges(1_000_003, 64 * 1024)
    assert pieces[0][0] == 0
    assert sum(length for _, length in pieces) == 1_000_003
    assert all(left[0] + left[1] == right[0] for left, right in zip(pieces, pieces[1:]))
    assert rtc.chunk_ranges(0) == []


def test_peer_capacity_is_multiplication():
    assert rtc.peer_capacity(3, 102_400) == 307_200
    assert rtc.peer_capacity(0, 102_400) == 0
    assert rtc.peer_capacity(5, 0) == 0


def test_plan_covers_file_and_respects_limit():
    total = 400_000
    plan = rtc.plan_swarm(total, ["pr_1", "pr_2", "pr_3"], limit_bytes=200_000)

    assert plan is not None
    assert plan.covers()
    assert plan.covered == total
    assert rtc.missing_ranges(plan.covered_ranges(), total) == []
    for peer, taken in plan.peer_totals().items():
        assert taken <= 200_000, f"с пира {peer} взяли больше лимита"
    assert set(plan.peer_totals()) == {"pr_1", "pr_2", "pr_3"}, "рой, а не один пир"
    assert all(item.length <= 200_000 for item in plan.ranges)


def test_plan_does_not_start_when_peers_are_few():
    # 0.1 МБ на пира × 3 = 300 КБ, а файл 1 МБ: рой не тянет — идём в источник.
    assert rtc.plan_swarm(1_048_576, ["pr_1", "pr_2", "pr_3"]) is None
    assert rtc.peer_capacity(3, rtc.PEER_FETCH_LIMIT) < 1_048_576


def test_plan_works_on_exact_capacity():
    limit = 102_400
    total = limit * 3
    plan = rtc.plan_swarm(total, ["pr_1", "pr_2", "pr_3"], limit_bytes=limit)

    assert plan is not None and plan.covers()
    assert sum(plan.peer_totals().values()) == total
    assert max(plan.peer_totals().values()) <= limit


def test_plan_needs_peers():
    assert rtc.plan_swarm(1000, []) is None
    assert rtc.plan_swarm(1000, ["pr_1"], limit_bytes=0) is None
    assert rtc.plan_swarm(0, ["pr_1"]) == rtc.SwarmPlan((), 0)


def test_plan_dedupes_peers_instead_of_doubling_capacity():
    assert rtc.plan_swarm(300_000, ["pr_1", "pr_1", "pr_1"]) is None
    plan = rtc.plan_swarm(200_000, ["pr_1", "pr_1"], limit_bytes=102_400)
    assert plan is None, "дубль пира не удваивает его лимит"


def test_plan_splits_chunk_when_peer_has_leftover():
    # Чанк 64 КБ, а лимит 100 КБ: второму чанку достаётся только остаток.
    plan = rtc.plan_swarm(200_000, ["pr_1", "pr_2"], limit_bytes=102_400)
    assert plan is not None and plan.covers()
    assert plan.peer_totals()["pr_1"] <= 102_400
    assert plan.peer_totals()["pr_2"] <= 102_400


def test_plan_ranges_only_touches_gaps():
    gaps = [(0, 1000), (5000, 500)]
    plan = rtc.plan_ranges(gaps, ["pr_1", "pr_2"], limit_bytes=1000)

    assert plan is not None and plan.covers()
    covered = sorted(plan.covered_ranges())
    assert sum(length for _, length in covered) == 1500
    assert rtc.missing_ranges(covered, 6000) == [(1000, 4000), (5500, 500)]


def test_plan_ranges_returns_none_when_gaps_too_big():
    assert rtc.plan_ranges([(0, 5000)], ["pr_1"], limit_bytes=1000) is None


# --- покрытие и сборка ---


def test_missing_ranges_whole_file_when_nothing_received():
    assert rtc.missing_ranges([], 1000) == [(0, 1000)]


def test_missing_ranges_survives_out_of_order_and_overlaps():
    covered = [(500, 300), (0, 500), (700, 100)]
    assert rtc.missing_ranges(covered, 1200) == [(800, 400)]
    assert rtc.missing_ranges([(0, 1200)], 1200) == []


def test_missing_ranges_ignores_non_positive_lengths():
    assert rtc.missing_ranges([(0, 0), (10, -5)], 100) == [(0, 100)]


def test_part_writer_assembles_chunks_in_any_order(tmp_path):
    payload = bytes(range(256)) * 800  # 204 800 байт
    target = tmp_path / "out.mp3.part"

    with rtc.PartWriter(target, len(payload)) as writer:
        writer.write(100_000, payload[100_000:150_000])
        writer.write(0, payload[0:70_000])
        writer.write(150_000, payload[150_000:])
        assert writer.missing() == [(70_000, 30_000)]
        writer.write(70_000, payload[70_000:100_000])
        assert writer.missing() == []

    assert target.stat().st_size == len(payload)
    assert target.read_bytes() == payload


def test_part_writer_rejects_out_of_bounds(tmp_path):
    with rtc.PartWriter(tmp_path / "out.part", 100) as writer:
        with pytest.raises(ValueError):
            writer.write(90, b"x" * 20)


# --- троттлинг отдачи ---


def test_throttle_delay_only_when_over_limit():
    assert rtc.throttle_delay(0.0, 1000, 0) == 0.0, "лимита нет — не спим"
    assert rtc.throttle_delay(1.0, 1000, 100) == 0.0, "1000 байт за секунду при 100 КБ/с — норм"
    # 300 КБ за секунду при лимите 100 КБ/с: лишние 200 КБ откладываются на 2 с.
    assert rtc.throttle_delay(1.0, 300 * 1024, 100) == pytest.approx(2.0)


def test_rate_limiter_does_nothing_without_limit():
    limiter = rtc.RateLimiter(0)
    asyncio.run(limiter.pace(10_000_000))  # не должно ни спать, ни падать
    assert rtc.RateLimiter(256).kbps == 256


# --- сигналинг ---


def test_hub_routes_signals_by_session_id():
    hub = rtc._SignalHub(client=None, peer_id="pr_1", peer_secret="s")

    async def scenario() -> tuple[bool, bool, bool]:
        queue = hub.register("session-a")
        second = hub.register("session-b")
        hit = hub.dispatch({"session_id": "session-a", "kind": "answer"})
        miss = hub.dispatch({"session_id": "session-unknown", "kind": "answer"})
        return hit, miss, queue.qsize() == 1 and second.qsize() == 0

    hit, miss, routed = asyncio.run(scenario())
    assert hit is True and routed is True
    assert miss is False, "сигнал чужой сессии не должен исчезать в общей очереди"


def make_client(handler) -> VpsClient:
    return VpsClient(
        "https://music.example",
        "demer",
        "secret",
        transport=httpx.MockTransport(handler),
    )


def test_rtc_signal_posts_secret_and_payload():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["secret"] = request.headers.get("x-peer-secret")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"status": "ok", "signal_id": 1})

    make_client(handler).rtc_signal(
        "pr_abcdef0123456789",
        "peer-secret",
        session_id="session-1",
        to_peer="pr_1111111111111111",
        kind="offer",
        payload={"sdp": "v=0"},
    )

    assert seen["path"] == "/api/rtc/signal"
    assert seen["secret"] == "peer-secret"
    assert seen["body"]["from_peer"] == "pr_abcdef0123456789"
    assert seen["body"]["to_peer"] == "pr_1111111111111111"
    assert seen["body"]["kind"] == "offer"
    assert seen["body"]["payload"] == {"sdp": "v=0"}


def test_rtc_poll_returns_signals():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        seen["secret"] = request.headers.get("x-peer-secret")
        return httpx.Response(
            200,
            json={
                "signals": [
                    {"kind": "answer", "from_peer": "pr_1", "session_id": "s", "payload": {}}
                ]
            },
        )

    signals = make_client(handler).rtc_poll("pr_abcdef0123456789", "peer-secret")

    assert len(signals) == 1
    assert signals[0]["kind"] == "answer"
    assert seen["params"]["peer_id"] == "pr_abcdef0123456789"
    assert seen["secret"] == "peer-secret"


def test_availability_reads_source():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/track/tr_1/availability"
        return httpx.Response(200, json={"source": "peers", "hash": "a" * 64})

    body = make_client(handler).availability("tr_1")
    assert body["source"] == "peers"


# --- интеграция с воркером (без реального WebRTC) ---


class FakeVps:
    def __init__(self, availability: dict) -> None:
        self._availability = availability
        self.asked: list[str] = []

    def availability(self, track_id: str) -> dict:
        self.asked.append(track_id)
        return self._availability


def make_worker(tmp_path, availability: dict, p2p: bool = True, **overrides):
    from worker.config import WorkerSettings
    from worker.main import Worker

    settings = WorkerSettings(
        vps_url="https://music.example",
        user="demer",
        password="secret",
        library=tmp_path / "library",
        state_dir=tmp_path / "state",
        peer_name="test-pc",
        public_endpoint=None,
        port=8090,
        poll_seconds=20,
        ffmpeg_dir=None,
        p2p=p2p,
        **overrides,
    )
    worker = Worker(settings, client=FakeVps(availability))
    worker.index.set_peer("pr_1111111111111111", "peer-secret")
    return worker


def test_peer_download_disabled_returns_none(tmp_path):
    worker = make_worker(tmp_path, {"source": "peers"}, p2p=False)
    assert worker.try_peer_download("tr_1") is None
    assert worker.client.asked == []


def test_peer_download_uses_swarm_and_returns_file(tmp_path, monkeypatch):
    worker = make_worker(
        tmp_path,
        {
            "source": "peers",
            "hash": "a" * 64,
            "peer_ids": ["pr_1", "pr_2"],
            "size": 200_000,
            "suffix": "mp3",
        },
    )
    monkeypatch.setattr(rtc, "aiortc_available", lambda: True)

    seen = {}

    def fake_swarm(client, peer_id, secret, blob_hash, peers, total_size, destination, **kwargs):
        seen["peers"] = list(peers)
        seen["size"] = total_size
        seen["kwargs"] = kwargs
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"audio")
        return destination

    monkeypatch.setattr(rtc, "fetch_blob_swarm", fake_swarm)

    produced, sha256, size, suffix, content_type = worker.try_peer_download("tr_1")

    assert seen["peers"] == ["pr_1", "pr_2"], "в рой идут все пиры сразу"
    assert seen["size"] == 200_000
    assert seen["kwargs"]["limit_bytes"] == rtc.PEER_FETCH_LIMIT
    assert seen["kwargs"]["parallel"] == rtc.PEER_PARALLEL
    assert produced.is_file()
    assert sha256 == "a" * 64
    assert size == 5
    assert suffix == "mp3"
    assert content_type == "audio/mpeg"


def test_peer_download_returns_none_when_swarm_fails(tmp_path, monkeypatch):
    worker = make_worker(
        tmp_path,
        {
            "source": "peers",
            "hash": "a" * 64,
            "peer_ids": ["pr_1", "pr_2"],
            "size": 200_000,
            "suffix": "mp3",
        },
    )
    monkeypatch.setattr(rtc, "aiortc_available", lambda: True)
    monkeypatch.setattr(rtc, "fetch_blob_swarm", lambda *a, **kw: None)

    assert worker.try_peer_download("tr_1") is None, "рой не сложился — воркер идёт в источник"


def test_peer_download_swallows_swarm_errors(tmp_path, monkeypatch):
    worker = make_worker(
        tmp_path,
        {"source": "peers", "hash": "a" * 64, "peer_ids": ["pr_1"], "size": 10, "suffix": "mp3"},
    )
    monkeypatch.setattr(rtc, "aiortc_available", lambda: True)

    def boom(*args, **kwargs):
        raise RuntimeError("aiortc упал")

    monkeypatch.setattr(rtc, "fetch_blob_swarm", boom)

    assert worker.try_peer_download("tr_1") is None


def test_peer_download_gives_up_when_peers_are_too_few(tmp_path, monkeypatch):
    # Настоящий планировщик: 3 пира × 0.1 МБ не закрывают 1 МБ.
    worker = make_worker(
        tmp_path,
        {
            "source": "peers",
            "hash": "a" * 64,
            "peer_ids": ["pr_1", "pr_2", "pr_3"],
            "size": 1_048_576,
            "suffix": "mp3",
        },
    )
    monkeypatch.setattr(rtc, "aiortc_available", lambda: True)

    assert worker.try_peer_download("tr_1") is None
    assert not (tmp_path / "state" / "tmp" / "tr_1.mp3").exists(), "ничего не начинали качать"


def test_peer_download_skips_when_no_peers(tmp_path, monkeypatch):
    worker = make_worker(tmp_path, {"source": "internet", "available": False})
    monkeypatch.setattr(rtc, "aiortc_available", lambda: True)

    assert worker.try_peer_download("tr_1") is None


def test_fetch_blob_swarm_returns_none_without_enough_peers(tmp_path):
    """Синхронная обёртка: план не сходится — выходим до aiortc и до файла."""
    target = tmp_path / "out.mp3"
    result = rtc.fetch_blob_swarm(
        client=None,
        peer_id="pr_self",
        peer_secret="secret",
        blob_hash="a" * 64,
        peers=["pr_1", "pr_2"],
        total_size=10_000_000,
        destination=target,
        limit_bytes=102_400,
    )
    assert result is None
    assert not target.exists()
    assert not target.with_suffix(".mp3.part").exists()
