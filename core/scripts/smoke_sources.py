"""Живой smoke серверного добытчика: YouTube и HitMo, замер, первые байты.

В pytest не входит и не должен: ходит в настоящую сеть и тратит время на 1 ядре.
Запуск руками (из любого каталога, пути скрипт правит сам):

    .\\.venv\\Scripts\\python.exe core\\scripts\\smoke_sources.py

Что проверяет по каждому треку:

1. `sources.resolve` находит ссылку и кладёт её в кэш (временная база в
   `%TEMP%`, после прогона каталог удаляется целиком).
2. Хост ссылки и хост **после редиректа** в allowlist: HitMo уводит mp3 на
   `cdn*.delicious*`, и это ровно тот случай, где легко стать открытым прокси.
3. `Range: bytes=0-2047` отдаёт байты и аудио-content-type — то есть поток
   действительно играется, а не только «адрес найден».
4. Время поиска и TTFB печатаются: на 1 vCPU это и есть метрика партии.

Печатаются только ASCII-результаты и хосты. Полные адреса не выводятся: в них
подпись и срок, а консоль иногда уезжает в чужой лог.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

# Скрипт лежит в core/scripts/, а импорты — пакетные: правим sys.path, чтобы
# работал и запуск из корня Dmu, и из core/.
DMU_ROOT = Path(__file__).resolve().parents[2]
for extra in (str(DMU_ROOT), str(DMU_ROOT / "core")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

from app import sources  # noqa: E402 — импорт после правки sys.path
from app.db import connect, init_db  # noqa: E402
from app.routes import player  # noqa: E402 — меряем настоящий код маршрута

# Треки подобраны по источнику: латиница → YouTube, кириллица → HitMo.
CASES = (
    ("youtube", "sm_yt", "Rammstein", "Sonne", 276),
    ("hitmo", "sm_hitmo", "Сплин", "Романс", 205),
)

RANGE_BYTES = 2048
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(f"{'OK  ' if condition else 'FAIL'} {name}{(' — ' + detail) if detail else ''}")
    if not condition:
        failures.append(name)


def first_bytes(url: str) -> tuple[bool, str, int, float, str]:
    """Первые байты по `Range`, с редиректами.

    Возвращает (ок, финальный хост, байт, TTFB, content-type). Статус и тип
    печатаются всегда: на успехе тоже важно видеть, что пришло именно аудио,
    а не страница-заглушка с кодом 200.
    """
    import httpx

    started = time.monotonic()
    try:
        with httpx.Client(
            headers={"User-Agent": USER_AGENT, "Range": f"bytes=0-{RANGE_BYTES - 1}"},
            timeout=30.0,
            follow_redirects=True,
        ) as client:
            with client.stream("GET", url) as response:
                content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
                size = 0
                for chunk in response.iter_bytes(1024):
                    size += len(chunk)
                    if size >= 512:
                        break
                host = response.url.host or ""
                elapsed = time.monotonic() - started
                print(
                    f"     status={response.status_code} content-type={content_type!r} "
                    f"host={host} bytes={size}"
                )
                ok = response.status_code in (200, 206) and size > 0 and content_type.startswith("audio/")
                return ok, host, size, elapsed, content_type
    except Exception as exc:  # noqa: BLE001 — smoke: любая ошибка это провал проверки
        elapsed = time.monotonic() - started
        print(f"     {type(exc).__name__}")
        return False, "", 0, elapsed, ""


def repeat_measure(url: str, mirrors, cdn) -> None:
    """Повтор через настоящий код маршрута: цепочка редиректов, потом кэш адреса.

    Меряет то, что видит человек: время до первых байт. Клиент общий, поэтому
    второй запрос идёт по уже открытому соединению и по запомненному адресу CDN.
    """
    settings = SimpleNamespace(hitmo_mirrors=mirrors, hitmo_cdn=cdn)

    async def once() -> tuple[float, int]:
        started = time.monotonic()
        upstream = await player._follow(url, {"range": f"bytes=0-{RANGE_BYTES - 1}"}, settings)
        size = 0
        async for chunk in upstream.aiter_raw():
            size = len(chunk)
            break
        await upstream.aclose()
        return time.monotonic() - started, size

    async def scenario() -> tuple[float, float, int, int, bool]:
        cold, size_cold = await once()
        warm, size_warm = await once()
        cached = player.cached_final(url) is not None
        await player.aclose_client()
        return cold, warm, size_cold, size_warm, cached

    cold, warm, size_cold, size_warm, cached = asyncio.run(scenario())
    check("repeat: first bytes", size_cold > 0 and size_warm > 0)
    # Для YouTube ссылка уже конечная: кэшировать нечего и незачем. Для HitMo
    # запоминание адреса CDN — это и есть выигрыш повтора.
    check("repeat: warm not slower", warm <= cold + 0.5)
    speedup = cold / warm if warm > 0 else 0.0
    cached_text = "yes" if cached else "no (редиректа нет)"
    print(
        f"     cold={cold:.2f}s warm={warm:.2f}s speedup={speedup:.1f}x final_cached={cached_text}"
    )


def run_case(db_path: Path, track_id: str, artist: str, title: str, duration: int) -> None:
    """Один трек: поиск, кэш, первые байты, повтор. Метки в выводе — ASCII (имя кейса)."""
    started = time.monotonic()
    try:
        stream = sources.resolve(db_path, track_id, artist, title, duration)
    except sources.SourceError:
        check(f"resolve: {track_id}", False, "источник не найден")
        return
    resolve_time = time.monotonic() - started

    host = urlparse(stream.url).hostname or ""
    print(
        f"     provider={stream.provider} host={host} "
        f"mime={stream.mime} expires_at={stream.expires_at} "
        f"resolve={resolve_time:.1f}s"
    )
    check(f"resolve: {track_id}", True)
    check(f"allowlist: {track_id}", sources.allowed_host(stream.url), host)

    # Второй вызов должен отработать из кэша: это и есть обещанные 0.3 с.
    cached_at = time.monotonic()
    cached = sources.resolve(db_path, track_id, artist, title, duration)
    cache_time = time.monotonic() - cached_at
    check(f"cache: {track_id}", cached.url == stream.url, f"{cache_time * 1000:.0f} ms")

    ok, final_host, size, ttfb, content_type = first_bytes(stream.url)
    check(
        f"first bytes: {track_id}",
        ok,
        f"host={final_host} type={content_type} bytes={size} ttfb={ttfb:.2f}s",
    )
    # Редирект мог увести на другой домен: он тоже обязан быть в allowlist.
    check(
        f"redirect host: {track_id}",
        bool(final_host) and sources.allowed_host(f"https://{final_host}/x"),
        final_host,
    )
    repeat_measure(stream.url, sources.DEFAULT_HITMO_MIRRORS, sources.DEFAULT_HITMO_CDN)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="dmu-smoke-sources-") as tmp:
        db_path = Path(tmp) / "smoke.db"
        init_db(db_path)
        with connect(db_path) as conn:
            conn.execute("INSERT INTO artists(id, name) VALUES('ar_smoke', 'Smoke')")
            for _, track_id, artist, title, duration in CASES:
                conn.execute(
                    "INSERT INTO tracks(id, artist_id, title, duration) VALUES(?, 'ar_smoke', ?, ?)",
                    (track_id, title, duration),
                )

        for _, track_id, artist, title, duration in CASES:
            run_case(db_path, track_id, artist, title, duration)
        # Каталог с базой (и её -wal/-shm) удаляет TemporaryDirectory: на диск
        # не остаётся ничего, аудио и не писалось.

    print(f"\n{'FAILED ' + str(len(failures)) if failures else 'all checks passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
