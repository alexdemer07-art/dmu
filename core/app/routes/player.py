"""Полный трек: `/api/play` (карточка) и `/api/stream/{track_id}` (звук).

Звук отдаёт серверный источник → честная ошибка, если его нет. Клиент не
выбирает: он просит трек, сервер сам знает, жив ли источник.

Поиск ссылок идёт в рабочих потоках. Для совместимого клиента HitMo
перенаправляется на проверенный CDN. Прочие потоки проксируются без хранения.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import threading
import time
from urllib.parse import urljoin

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, StreamingResponse

from .. import sources
from ..db import connect
from ..subsonic import SubsonicError, current_user
from ..tracks import TrackCard, ensure_track, resolve_track_id
from ..users import Principal

router = APIRouter()

log = logging.getLogger("dmu.core.player")
# В проде uvicorn работает на уровне warning. Открываем только обезличенные
# события воспроизведения, не включая журнал HTTP с параметрами авторизации.
metrics_log = log.getChild("metrics")
metrics_log.setLevel(logging.INFO)
if not metrics_log.hasHandlers():
    metrics_log.addHandler(logging.StreamHandler())

TIMEOUT = httpx.Timeout(10.0, read=None)
# Сколько редиректов источника проходим вручную. HitMo уводит mp3 на CDN, то
# есть минимум один; больше трёх — это уже петля или чужая подстава.
MAX_REDIRECTS = 3
# Ответы источника, после которых ссылка считается протухшей.
STALE_STATUSES = frozenset({403, 404, 410})
# Редиректы, которые проходим сами, проверяя каждый хост.
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
# Заголовки ответа источника, которые клиенту можно показать как есть.
PASS_THROUGH_HEADERS = (
    "content-type",
    "content-length",
    "content-range",
    "accept-ranges",
    "etag",
    "last-modified",
)

# Сколько верим конечному адресу CDN. HitMo срока не даёт вовсе, а CDN меняет
# подпись в адресе: полчаса — осторожная середина. Ответ 403 снимает запись
# досрочно, поэтому протухший адрес не залипает.
FINAL_URL_TTL = 30 * 60

# Потолок подсказок в памяти. Кэш — ускорение, а не данные: за долгую сессию
# без потолка он тихо рос бы адресами всех сыгранных треков.
MAX_FINAL_URLS = 512

# Конечный адрес после редиректов: ключ — исходный адрес источника.
# Живёт в памяти процесса: после рестарта первый клик снова пройдёт цепочку.
_FINAL: dict[str, tuple[str, dt.datetime]] = {}
_FINAL_LOCK = threading.Lock()

# Общий keep-alive клиент. Без него каждый клик платил TLS-рукопожатие до
# зеркала и до CDN заново — это и была половина «повтора за 3–5 с».
_CLIENT: httpx.AsyncClient | None = None
_CLIENT_LOOP: asyncio.AbstractEventLoop | None = None


def _now() -> dt.datetime:
    """UTC без зоны: в памяти сравниваем те же отметки, что и в SQLite."""
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def remember_final(origin: str, final: str, *, now: dt.datetime | None = None) -> None:
    """Запоминает, куда источник увёл файл. Тот же адрес не запоминаем: смысла нет."""
    if not origin or not final or origin == final:
        return
    moment = now or _now()
    until = moment + dt.timedelta(seconds=FINAL_URL_TTL)
    with _FINAL_LOCK:
        if len(_FINAL) >= MAX_FINAL_URLS:
            # Сначала выбрасываем протухшее: свежие подсказки полезнее.
            for key, (_, deadline) in list(_FINAL.items()):
                if deadline <= moment:
                    _FINAL.pop(key, None)
        _FINAL[origin] = (final, until)
        # Всё ещё тесно — вытесняем самый старый вход (dict хранит порядок).
        while len(_FINAL) > MAX_FINAL_URLS:
            _FINAL.pop(next(iter(_FINAL)))


def cached_final(origin: str, *, now: dt.datetime | None = None) -> str | None:
    """Живой конечный адрес или `None`. Протухшую запись выбрасываем заодно."""
    if not origin:
        return None
    moment = now or _now()
    with _FINAL_LOCK:
        row = _FINAL.get(origin)
        if row is None:
            return None
        final, until = row
        if until <= moment:
            _FINAL.pop(origin, None)
            return None
        return final


def forget_final(origin: str) -> None:
    """Забыть конечный адрес: CDN его не признал, значит кэш соврал."""
    if not origin:
        return
    with _FINAL_LOCK:
        _FINAL.pop(origin, None)
        _VERIFIED.pop(origin, None)


def _shared_client() -> httpx.AsyncClient:
    """Клиент на процесс: соединения с зеркалом и CDN переиспользуются.

    Клиент держит пул соединений своего event loop, поэтому в другом (или уже
    закрытом) цикле создаём новый. В бою цикл один, в тестах — свой на каждый
    `TestClient`.
    """
    global _CLIENT, _CLIENT_LOOP
    loop = asyncio.get_running_loop()
    if _CLIENT is not None and (_CLIENT.is_closed or _CLIENT_LOOP is not loop):
        _CLIENT = None
        _CLIENT_LOOP = None
    if _CLIENT is None:
        _CLIENT = httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
        _CLIENT_LOOP = loop
    return _CLIENT


async def aclose_client() -> None:
    """Закрывает общий клиент. Вызывается на остановке приложения."""
    global _CLIENT, _CLIENT_LOOP
    client, _CLIENT, _CLIENT_LOOP = _CLIENT, None, None
    if client is not None and not client.is_closed:
        await client.aclose()


# Сколько треков прогреваем за один запрос.
# Замер 2026-12-01: пока резолв шёл в YouTube, холодный старт стоил 4–13 с и
# десяток вперёд — это две минуты работы ядра. Теперь первым ищется HitMo
# (0,4–4 с, медиана 0,3 с по кэшу), поэтому пятнадцать вперёд — это меньше
# десяти секунд и кнопка «играть» всё равно ждёт максимум один поиск.
# Потолок нужен как страховка, а не как экономия: ссылка живёт 6 ч.
WARM_LIMIT = 15


def warm_tracks(settings, cards) -> int:
    """Готовит ссылки для первых треков волны, уступая настоящим кликам.

    Синхронная нарочно: маршрут отдаёт её фоновой задаче, а та уходит в
    threadpool и не держит event loop. Внутри — тот же `sources.resolve`, что у
    клика, поэтому повторный поиск не запускается: ссылка уже лежит в кэше.

    Возвращает число треков, для которых ссылка действительно нашлась.
    """
    ready = 0
    epoch = sources.warm_epoch()
    for card in list(cards or [])[:WARM_LIMIT]:
        # Человек уже ждёт свой трек: прогрев не повод ставить его в очередь
        # за тремя чужими поисками.
        if sources.warm_epoch() != epoch or sources.is_resolving():
            break
        try:
            with connect(settings.db_path) as conn:
                track = ensure_track(conn, card)
            sources.resolve(
                settings.db_path,
                track,
                card.artist or "",
                card.title,
                card.duration,
                mirrors=settings.hitmo_mirrors,
                cdn=settings.hitmo_cdn,
                background=True, epoch=epoch,
            )
        except sources.SourceError:
            continue
        except Exception as exc:  # noqa: BLE001 — фон не должен ронять поток
            log.warning("прогрев %s: %s", card.id, type(exc).__name__)
            continue
        ready += 1
    return ready


@router.post("/play")
def play(request: Request, card: TrackCard, user: Principal = Depends(current_user)) -> object:
    """Заводит карточку в каталог и говорит, где взять звук.

    Лайк здесь не появляется: «играть» и «сохранить» — разные намерения, и
    прослушивание не должно наполнять библиотеку.
    """
    with connect(request.app.state.settings.db_path) as conn:
        track = ensure_track(conn, card)
    return {"status": "ok", "track_id": track, "stream": f"/api/stream/{track}"}


def warm_ids(settings, track_ids, limit: int = WARM_LIMIT, *, upcoming=False, epoch=None) -> int:
    """Готовит ссылки для треков, которые клиент сыграет следующими.

    Зачем: холодный поиск источника — это 4–13 секунд тишины между треками
    (замер на боевом VPS), а из кэша — сотая секунды. Волна знает очередь
    заранее, поэтому «следующий» можно резолвить, пока играет текущий.

    Уступает человеку: если идёт настоящий поиск по клику, фон останавливается,
    иначе очередь прогрева встала бы поперёк кнопки «играть».
    """
    ready = 0
    if epoch is None:
        epoch = sources.warm_epoch()
    seen: set[str] = set()
    with connect(settings.db_path) as conn:
        for track_id in [str(item) for item in track_ids or []][:limit]:
            # Человек нажал «играть» — его поиск важнее остатка нашей очереди.
            if sources.warm_epoch() != epoch:
                break
            if not upcoming and sources.is_resolving():
                break
            canonical = resolve_track_id(conn, track_id)
            if canonical in seen:
                continue
            seen.add(canonical)
            row = conn.execute(
                "SELECT t.id, t.title, COALESCE(a.name, '') AS artist, t.duration "
                "FROM tracks t LEFT JOIN artists a ON a.id = t.artist_id WHERE t.id = ?",
                (canonical,),
            ).fetchone()
            if row is None:
                continue
            try:
                sources.resolve(
                    settings.db_path,
                    row["id"],
                    row["artist"],
                    row["title"],
                    row["duration"],
                    mirrors=settings.hitmo_mirrors,
                    cdn=settings.hitmo_cdn,
                    background=True, upcoming=upcoming, epoch=epoch,
                )
            except sources.SourceError:
                continue
            except Exception as exc:  # noqa: BLE001 — фон не должен ронять поток
                log.warning("прогрев %s: %s", track_id, type(exc).__name__)
                continue
            ready += 1
    return ready


async def _resolve_source(settings, track: str, *, prefetch: bool = False) -> sources.Stream:
    """Прямая ссылка с сервера: артист и название берутся из каталога.

    `sources.resolve` синхронный (семафор + подпроцесс `yt-dlp`), поэтому уходит
    в поток: иначе один поиск останавливает все запросы, включая `/healthz`.
    """
    with connect(settings.db_path) as conn:
        track = resolve_track_id(conn, track)
        row = conn.execute(
            "SELECT t.title, COALESCE(a.name, '') AS artist, t.duration FROM tracks t "
            "LEFT JOIN artists a ON a.id = t.artist_id WHERE t.id = ?",
            (track,),
        ).fetchone()
    if row is None:
        raise SubsonicError(70, f"Song not found: {track}")

    lookup_started = time.monotonic()
    try:
        return await asyncio.to_thread(
            sources.resolve,
            settings.db_path,
            track,
            row["artist"],
            row["title"],
            row["duration"],
            mirrors=settings.hitmo_mirrors,
            cdn=settings.hitmo_cdn,
            background=prefetch, upcoming=prefetch,
        )
    except sources.SourceError:
        metrics_log.info("DMU_PLAYBACK event=resolve_error ms=%d", (time.monotonic() - lookup_started) * 1000)
        raise SubsonicError(70, f"Источник не найден: {track}") from None


async def _open_source(url: str, headers: dict[str, str]):
    """Открывает поток с источника общим keep-alive клиентом.

    Клиент не закрываем: соединение возвращается в пул вместе с ответом
    (`upstream.aclose()`), и следующий клик не платит TLS-рукопожатие заново.
    """
    client = _shared_client()
    request = client.build_request("GET", url, headers=headers)
    try:
        return await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        # Текст httpx содержит полный подписанный URL — клиенту только тип.
        raise SubsonicError(0, f"источник недоступен: {type(exc).__name__}") from exc


async def _follow(url: str, headers: dict[str, str], settings) -> object:
    """Идёт за источником вручную и проверяет **каждый** хост по пути.

    `follow_redirects=True` здесь был бы открытым прокси: источник (или тот, кто
    им притворился) увёл бы сервер на любой адрес, и мы бы честно его отдали.

    Первым делом пробуем запомненный конечный адрес: у HitMo это CDN, и тогда
    один запрос заменяет цепочку «зеркало → 302 → CDN». Если CDN ответил
    403/404, кэш соврал — забываем адрес и идём полной цепочкой.
    """
    known = cached_final(url)
    if known:
        if not sources.allowed_host(
            known, mirrors=settings.hitmo_mirrors, cdn=settings.hitmo_cdn
        ):
            forget_final(url)
        else:
            upstream = await _open_source(known, headers)
            if upstream.status_code not in REDIRECT_STATUSES | STALE_STATUSES:
                return upstream
            await upstream.aclose()
            forget_final(url)

    current = url
    for _ in range(MAX_REDIRECTS + 1):
        if not sources.allowed_host(
            current, mirrors=settings.hitmo_mirrors, cdn=settings.hitmo_cdn
        ):
            raise SubsonicError(70, "Источник предложил адрес вне allowlist")
        upstream = await _open_source(current, headers)
        if upstream.status_code not in REDIRECT_STATUSES:
            if current != url:
                remember_final(url, current)
            return upstream

        location = upstream.headers.get("location")
        await upstream.aclose()
        if not location:
            raise SubsonicError(70, "Источник ответил редиректом без адреса")
        current = urljoin(current, location)

    raise SubsonicError(70, "Источник зациклил редиректы")


def _stream_response(upstream) -> StreamingResponse:
    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()

    passthrough = {key: upstream.headers[key] for key in PASS_THROUGH_HEADERS if key in upstream.headers}
    return StreamingResponse(
        body(),
        status_code=upstream.status_code,
        headers=passthrough,
        media_type=passthrough.get("content-type"),
    )


# Сколько ждём подтверждения ссылки перед 302. CDN отвечает первым байтом за
# 0,1–0,3 с; дольше — это уже «сегодня медленно», и держать человека из-за
# проверки незачем: клиент подождёт сам, у него таймаут на чтение больше.
PROBE_TIMEOUT = 1.0
PROBE_TTL = 60
_VERIFIED: dict[str, tuple[str, float]] = {}


async def _probe(url: str, headers: dict[str, str], settings) -> tuple[str, str | None]:
    """Проверка ссылки перед редиректом: `('alive'|'dead'|'unknown', адрес)`.

    Нужна для редиректа: клиенту отдаётся адрес CDN, и сервер больше не увидит
    ответа. Но проверка не имеет права задерживать звук — поэтому таймаут на
    неё свой и короткий, а «не успел ответить» не равен «ссылка умерла».
    `dead` — только явный отказ (403/404/410), тогда ссылку надо разрешить заново.
    """
    with _FINAL_LOCK:
        known = _VERIFIED.get(url)
    if known and known[1] > time.monotonic() and sources.allowed_host(
        known[0], mirrors=settings.hitmo_mirrors, cdn=settings.hitmo_cdn
    ):
        return "alive", known[0]
    try:
        upstream = await asyncio.wait_for(
            _follow(url, headers, settings), timeout=PROBE_TIMEOUT
        )
    except (TimeoutError, SubsonicError) as exc:
        # Медленный или привередливый CDN: отдаём адрес как есть, а клиент
        # разберётся сам. Пустая тишина из-за проверки хуже возможной ошибки.
        log.debug("проба не удалась за %.1f с: %s", PROBE_TIMEOUT, type(exc).__name__)
        return "unknown", cached_final(url) or url
    try:
        if upstream.status_code in STALE_STATUSES or upstream.status_code >= 400:
            return "dead", None
        # Цепочка редиректов запомнена в `_follow`: отдаём конечный адрес,
        # чтобы клиент не повторял её сам на каждый байт-запрос.
        target = cached_final(url) or url
        with _FINAL_LOCK:
            _VERIFIED[url] = (target, time.monotonic() + PROBE_TTL)
            if len(_VERIFIED) > MAX_FINAL_URLS:
                _VERIFIED.pop(next(iter(_VERIFIED)))
        return "alive", target
    finally:
        await upstream.aclose()


async def _play_from_source(request: Request, track: str, *, redirect: bool = False) -> object:
    settings = request.app.state.settings
    with connect(settings.db_path) as conn:
        track = resolve_track_id(conn, track)
    headers: dict[str, str] = {}
    if range_header := request.headers.get("range"):
        headers["range"] = range_header

    # Живой клик: остаток фонового прогрева больше не нужен, а очередь за
    # семафором — это секунды тишины у человека.
    prefetch = request.query_params.get("prefetch") == "1"
    if not prefetch:
        sources.abandon_warm()

    async def resolve():
        if prefetch:
            return await _resolve_source(settings, track, prefetch=True)
        return await _resolve_source(settings, track)

    started = time.monotonic()
    found = await resolve()

    prefetch_request = request.query_params.get("prefetch") == "1"
    resolved = time.monotonic()

    def report(route: str) -> None:
        metrics_log.info(
            "DMU_PLAYBACK event=stream_ready route=%s provider=%s prefetch=%s resolve_ms=%d open_ms=%d",
            route, found.provider, prefetch_request, (resolved - started) * 1000,
            (time.monotonic() - resolved) * 1000,
        )

    if redirect and found.provider == sources.PROVIDER_HITMO:
        # HitMo отдаёт mp3 с любого IP, поэтому байты можно отправить прямо с
        # CDN: сервер не гоняет звук через себя (это и есть E0). Заодно телефон
        # качает параллельно сколько угодно треков, не деля одну трубу VPS.
        verdict, alive = await _probe(found.url, {"Range": "bytes=0-0"}, settings)
        if verdict == "dead":
            forget_final(found.url)
            sources.invalidate(settings.db_path, track, found.provider)
            found = await resolve()
            if found.provider == sources.PROVIDER_HITMO:
                verdict, alive = await _probe(found.url, {"Range": "bytes=0-0"}, settings)
        if alive is not None:
            log.debug(
                "трек %s: 302 на CDN за %.2f с (%s)", track, time.monotonic() - started, verdict
            )
            report("cdn")
            return RedirectResponse(alive, status_code=302)

    upstream = await _follow(found.url, headers, settings)

    if upstream.status_code in STALE_STATUSES:
        # Ссылка была живой по сроку, но источник её не признал: забываем и
        # разрешаем ровно один раз. Второй отказ — это уже «источника нет».
        await upstream.aclose()
        forget_final(found.url)
        sources.invalidate(settings.db_path, track, found.provider)
        found = await resolve()
        upstream = await _follow(found.url, headers, settings)

    if upstream.status_code >= 400:
        await upstream.aclose()
        raise SubsonicError(70, f"Источник ответил {upstream.status_code}")

    # DEBUG, а не INFO: строка нужна для замера повтора, но не для каждого клика.
    log.debug("трек %s: поток открыт за %.2f с", track, time.monotonic() - started)
    report("proxy")
    return _stream_response(upstream)


@router.get("/stream/{track_id}")
async def stream(
    request: Request, track_id: str, user: Principal = Depends(current_user)
) -> object:
    """Звук трека из серверного источника."""
    return await _play_from_source(request, track_id)


@router.get("/source/{track_id}")
async def source(
    request: Request, track_id: str, user: Principal = Depends(current_user)
) -> object:
    """Прямая ссылка на звук для клиента, без транзита байтов через сервер.

    HitMo отдаёт mp3 с любого IP, поэтому сервер резолвит и возвращает адрес —
    клиент качает напрямую с CDN. YouTube так нельзя: его ссылка привязана к
    IP сервера, поэтому клиенту отдаётся маркер `resolve: client`, а устройство
    резолвит само (встроенный YouTube-экстрактор). Так VPS не гоняет звук вовсе.
    """
    settings = request.app.state.settings
    with connect(settings.db_path) as conn:
        canonical = resolve_track_id(conn, track_id)
        row = conn.execute(
            "SELECT t.title, COALESCE(a.name, '') AS artist, t.duration FROM tracks t "
            "LEFT JOIN artists a ON a.id = t.artist_id WHERE t.id = ?",
            (canonical,),
        ).fetchone()
    if row is None:
        # Клиент обязан сначала завести карточку через `/api/play`.
        raise SubsonicError(70, f"Song not found: {track_id}")

    try:
        found = await asyncio.to_thread(
            sources.resolve,
            settings.db_path,
            canonical,
            row["artist"],
            row["title"],
            row["duration"],
            mirrors=settings.hitmo_mirrors,
            cdn=settings.hitmo_cdn,
            providers=(sources.PROVIDER_HITMO,),
        )
    except sources.SourceError:
        # HitMo не нашёл — это не ошибка запроса: YouTube-ссылку клиент достанет
        # сам, она всё равно привязана к его IP, а не к серверному.
        return {"status": "ok", "provider": sources.PROVIDER_YOUTUBE, "resolve": "client"}

    return {
        "status": "ok",
        "provider": found.provider,
        "url": found.url,
        "mime": found.mime,
        "expires_at": found.expires_at,
        "headers": {},
    }


__all__ = ["router"]
