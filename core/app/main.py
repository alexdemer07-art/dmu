"""dmu-core: справочник и диспетчер. Живёт на слабом VPS, аудио не хранит.

Запуск: uvicorn app.main:app --host 127.0.0.1 --port 8080
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

# На старых Python .mjs неизвестен и отдаётся как octet-stream — браузер не примет модуль.
mimetypes.add_type("text/javascript", ".mjs")
# sw.js обязан уехать именно как JS: с text/plain браузер отказывается
# регистрировать service worker. На Windows тип .js иногда приходит из реестра,
# поэтому перебиваем его явно, в strict-таблице.
mimetypes.add_type("text/javascript", ".js", strict=True)
# Манифест PWA: без application/manifest+json браузер ругается, а иногда и игнорирует.
mimetypes.add_type("application/manifest+json", ".webmanifest", strict=True)
# Обновление из приложения: APK лежит в той же статике (`web/DMU.apk`). Без
# этой строки он уедет как octet-stream — скачается, но браузер не предложит
# установку, а человек решит, что кнопка «сломалась».
mimetypes.add_type("application/vnd.android.package-archive", ".apk", strict=True)

from .config import WEB_DIR, Settings, load_settings
from . import catalog, charts, covers, enrich, genres, home, podcasts, stats
from .csrf import CsrfError
from .db import connect, init_db, prune_legacy_mix_playlists
from .listens import prune as prune_listens
from .wave import prune_plays
from .limits import (
    DEFAULT_LISTEN_LIMIT,
    DEFAULT_LISTEN_WINDOW,
    DEFAULT_LOGIN_LIMIT,
    DEFAULT_LOGIN_WINDOW,
    DEFAULT_REGISTER_LIMIT,
    DEFAULT_REGISTER_WINDOW,
    DEFAULT_REST_LOGIN_LIMIT,
    DEFAULT_REST_LOGIN_WINDOW,
    DEFAULT_WAVE_LIMIT,
    DEFAULT_WAVE_WINDOW,
    AttemptLimiter,
)
from .routes import (
    admin,
    annotation,
    api,
    auth,
    browsing,
    collections,
    fallback,
    invite_page,
    lists,
    media,
    player,
    preview,
    system,
    usage,
)
from .routes import podcasts as podcast_routes
from .subsonic import SERVER_VERSION, SubsonicError, error_response, make_auth_dependency
from .users import bootstrap_user

logger = logging.getLogger("dmu.core")


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Старт: чистка старых прослушиваний. Стоп: закрыть клиент источника.

    `plays` растёт на две строки за каждый трек, а волне нужны окна 30 и 14
    дней. Удаление при рестарте дешевле таймера и не мешает запросам.

    Иначе uvicorn оставляет живые сокеты и пишет предупреждения: пул соединений
    с зеркалом и CDN — это ресурс, который надо отдать явно.
    """
    try:
        removed = prune_plays(app.state.settings.db_path)
        if removed:
            logger.info("чистка plays: удалено %s старых записей", removed)
    except Exception as exc:  # noqa: BLE001 — чистка не повод не подниматься
        logger.warning("чистка plays не удалась: %s", type(exc).__name__)
    try:
        # Журнал прослушиваний чистится тут же: рестарт — единственный момент,
        # когда приложение точно не занято запросами. Между рестартами работает
        # ленивая чистка при каждой записи (`listens.record`).
        with connect(app.state.settings.db_path) as conn:
            dropped = prune_listens(conn)
        if dropped:
            logger.info("чистка listens: удалено %s старых записей", dropped)
    except Exception as exc:  # noqa: BLE001 — и это тоже не повод не подниматься
        logger.warning("чистка listens не удалась: %s", type(exc).__name__)
    try:
        with connect(app.state.settings.db_path) as conn:
            stats.maybe_rollup(conn)
    except Exception as exc:  # noqa: BLE001 — свёртка не повод не подниматься
        logger.warning("свёртка статистики не удалась: %s", type(exc).__name__)
    try:
        # «Микс дня» удалён из клиента; его старый серверный плейлист (если успел
        # материализоваться) чистим идемпотентно, другие плейлисты не трогаем.
        dropped_mix = prune_legacy_mix_playlists(app.state.settings.db_path)
        if dropped_mix:
            logger.info("удалён старый плейлист «Микс дня»: %s", dropped_mix)
    except Exception as exc:  # noqa: BLE001 — чистка не повод не подниматься
        logger.warning("чистка старого микса не удалась: %s", type(exc).__name__)
    # Per-track метаданные и жанры: фон добирает лайкнутое и кандидатов пула.
    # Старый фоновый рост MusicBrainz-меток выключен: MB остаётся последним
    # fallback'ом.
    enrich_task = asyncio.create_task(enrich.enrich_loop(app.state.settings.db_path))
    # Дневные снимки чартов мира и РФ: на старте догоняют пропущенный день,
    # дальше обновляются в 00:00 МСК. Ошибки сети не роняют сервис.
    charts_task = asyncio.create_task(charts.charts_loop(app.state.settings.db_path))
    # Жанры всех лайкнутых артистов (всех пользователей) — медленно, в фоне:
    # волна видит не только топ-12 вкуса, а всех, кого человек лайкал.
    genres_task = asyncio.create_task(genres.liked_genres_loop(app.state.settings.db_path))
    # Списки альбомов любимых артистов — тоже в фоне: полка новинок читает их из
    # кэша, а веер запросов к Deezer из ответа на запрос не уходит.
    albums_task = asyncio.create_task(home.liked_albums_loop(app.state.settings.db_path))
    # Подкасты: обновляем ленты избранных шоу, чтобы новые выпуски появлялись сами.
    podcast_task = asyncio.create_task(
        podcasts.podcast_refresh_loop(app.state.settings.db_path)
    )
    try:
        yield
    finally:
        enrich_task.cancel()
        charts_task.cancel()
        genres_task.cancel()
        albums_task.cancel()
        podcast_task.cancel()
        for task in (enrich_task, charts_task, genres_task, albums_task, podcast_task):
            try:
                await task
            except asyncio.CancelledError:
                pass
        await player.aclose_client()
        await catalog.aclose()
        await covers.aclose()
        await podcasts.aclose()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    init_db(settings.db_path)
    # Первый запуск и переход со старой схемы: владелец из DMU_USER/DMU_PASSWORD.
    # Дальше окружение пароль не переписывает — пользователи живут в базе.
    bootstrap_user(settings)

    app = FastAPI(
        title="DMU core",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        lifespan=_lifespan,
    )
    app.state.settings = settings
    # Лимиты попыток живут на приложении, а не в модуле: у каждого процесса
    # свой счётчик, и рестарт сервиса честно начинает с чистого листа.
    app.state.login_limiter = AttemptLimiter(DEFAULT_LOGIN_LIMIT, DEFAULT_LOGIN_WINDOW)
    app.state.register_limiter = AttemptLimiter(DEFAULT_REGISTER_LIMIT, DEFAULT_REGISTER_WINDOW)
    # Тот же пароль, другая дверь: `/rest` перебирается мимо веба, поэтому
    # счётчик неудач нужен и здесь (см. `subsonic.make_auth_dependency`).
    app.state.rest_login_limiter = AttemptLimiter(
        DEFAULT_REST_LOGIN_LIMIT, DEFAULT_REST_LOGIN_WINDOW
    )
    # Волна делает до десятка запросов в Deezer на холодном кэше: без счётчика
    # один кривой клиент выедает лимиты каталога и терпение VPS.
    app.state.wave_limiter = AttemptLimiter(DEFAULT_WAVE_LIMIT, DEFAULT_WAVE_WINDOW)
    # Замеры: честному клиенту нужно 2 пакета в минуту, остальное — попытка
    # нарисовать себе статистику. Считаем по пользователю, а не по IP: IP мы
    # вообще не храним.
    app.state.listen_limiter = AttemptLimiter(DEFAULT_LISTEN_LIMIT, DEFAULT_LISTEN_WINDOW)
    require_auth = make_auth_dependency(settings)
    protected = [Depends(require_auth)]

    @app.exception_handler(SubsonicError)
    def _subsonic_error(_: Request, exc: SubsonicError) -> JSONResponse:
        # Subsonic всегда отдаёт 200 и ошибку внутри тела.
        return error_response(exc.code, exc.message)

    @app.exception_handler(CsrfError)
    def _csrf_error(_: Request, exc: CsrfError) -> JSONResponse:
        # Здесь 200 было бы ошибкой: клиент решит, что запрос прошёл.
        return JSONResponse(
            {"status": "failed", "error": exc.message},
            status_code=exc.status_code,
            media_type="application/json; charset=utf-8",
        )

    @app.exception_handler(Exception)
    def _unhandled_error(request: Request, exc: Exception) -> JSONResponse:
        # Клиент не должен видеть голый "Internal Server Error": он решит, что сервер мёртв.
        logger.exception("unhandled error on %s: %s", request.url.path, exc)
        return error_response(0, "Internal error, see server log")

    @app.middleware("http")
    async def _revalidate_shell(request: Request, call_next):
        """Оболочка перепроверяется при каждой загрузке, данные — нет.

        Без `cache-control` браузер и WebView кэшируют модули по собственной
        эвристике (доля от возраста файла). Человек перезапускал приложение и
        получал старый интерфейс — выглядело как «фикс не приехал». Данные
        (`/api`, `/rest`) не трогаем: их кэш запрещён отдельно, а `no-cache`
        здесь означал бы лишний круг на каждый запрос.
        """
        response = await call_next(request)
        # Решаем по типу ответа, а не по пути: `/` — это index.html, страница
        # приглашения — тоже HTML, а `/api/*` отдаёт JSON и не трогается.
        ctype = response.headers.get("content-type", "")
        if ctype.startswith(("text/html", "text/javascript", "application/manifest+json")):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/healthz")
    def healthz() -> dict:
        # Никаких путей и внутренностей: этот адрес открыт наружу.
        return {"status": "ok"}

    for module in (system, browsing, lists, annotation, media):
        app.include_router(module.router, prefix="/rest", dependencies=protected)

    app.include_router(collections.rest, prefix="/rest", dependencies=protected)

    # Наш API: каталог, лайки, импорт, настройки вкуса.
    app.include_router(collections.router, prefix="/api", dependencies=protected)
    app.include_router(api.router, prefix="/api", dependencies=protected)
    # Полный трек: карточка в каталог и звук из серверного источника.
    app.include_router(player.router, prefix="/api", dependencies=protected)
    # Превью: сервер сам берёт свежий токен Deezer и отдаёт аудио транзитом.
    app.include_router(preview.router, prefix="/api", dependencies=protected)
    # Замеры прослушивания (любой вошедший) и сводка дашборда (только владелец).
    app.include_router(usage.router, prefix="/api", dependencies=protected)
    app.include_router(admin.router, prefix="/api", dependencies=protected)
    # Подкасты: отдельный раздел, не смешанный с музыкальным каталогом.
    app.include_router(podcast_routes.router, prefix="/api", dependencies=protected)
    # Вход, выход и регистрация — единственные открытые роуты `/api`:
    # без них войти нечем. Внутри `/auth/*` сам решает, когда нужен CSRF.
    app.include_router(auth.router, prefix="/api")

    # Последним из API: всё, что не реализовано явно.
    app.include_router(fallback.router, prefix="/rest", dependencies=protected)

    # Страница инвайта живёт до монтирования статики: иначе `/` перехватит путь.
    app.include_router(invite_page.router)

    web_dir = WEB_DIR
    if (web_dir / "index.html").is_file():

        @app.get("/sw.js")
        def service_worker() -> object:
            """Service worker отдаём отдельным роутом — ради заголовка кэша.

            Браузер кэширует `sw.js` как обычный файл, и без `no-cache` старая
            версия воркера может жить месяцами: оболочка «не обновляется», хотя
            на сервере уже новая. `FileResponse` вместо монтирования — потому
            что статике такой заголовок не задать.
            """
            return FileResponse(
                web_dir / "sw.js",
                media_type="text/javascript",
                headers={"Cache-Control": "no-cache"},
            )

        @app.get("/admin")
        def admin_page() -> object:
            """Дашборд владельца. Разметка открыта, данные — за API.

            Страницу не прячем за проверку сессии: без неё человек, у которого
            cookie протухла, получил бы 403 на весь документ и не увидел бы
            ссылку «войди». Доступ к данным и действиям проверяет `/api/admin`.
            """
            page = web_dir / "admin.html"
            if not page.is_file():
                raise HTTPException(status_code=404, detail="admin.html не найден")
            return FileResponse(page, media_type="text/html")

        app.mount("/", StaticFiles(directory=web_dir, html=True), name="web")
    else:

        @app.get("/")
        def index() -> object:
            return JSONResponse(
                {
                    "service": "DMU core",
                    "version": SERVER_VERSION,
                    "subsonic_api": "/rest/ping.view",
                    "health": "/healthz",
                    "note": "Web UI is missing on this install.",
                },
                media_type="application/json; charset=utf-8",
            )

    return app


app = create_app()
