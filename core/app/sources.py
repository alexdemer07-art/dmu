"""Добытчик прямой ссылки на аудио. Аудио на диск не пишется.

Сервер сам находит источник и получает прямой адрес потока, но ничего не
сохраняет на диск: только строку в `source_streams` со сроком годности. Ссылка
привязана к IP сервера и живёт часами, поэтому отдавать её клиенту нельзя —
проксирует партия 2 (`routes/player.py`).

Порядок источников: HitMo первым, YouTube запасным. Разбор разметки HitMo
живёт в `app/hitmo.py` — рядом с остальным серверным кодом.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import subprocess
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from subprocess import TimeoutExpired
from urllib.parse import parse_qs, urlparse

from . import hitmo
from .db import connect
from .hitmo import HitmoTrack

log = logging.getLogger("dmu.core.sources")

PROVIDER_YOUTUBE = "youtube"
PROVIDER_HITMO = "hitmo"

# Зеркала HitMo. Список приходит из конфигурации (`DMU_HITMO_MIRRORS`), здесь —
# значения по умолчанию: без них модуль непригоден, пока config его не настроил.
DEFAULT_HITMO_MIRRORS = ("https://ru.hitmoz.org", "https://ru.hitmox.net")

# CDN YouTube: имена вида rr3---sn-4g5e6nez.googlevideo.com, поэтому проверяем
# суффикс по точке, а не `endswith` без неё (иначе пройдёт `notgooglevideo.com`).
YOUTUBE_HOST = "googlevideo.com"

# Куда HitMo редиректит mp3: домен CDN меняется от запроса к запросу, поэтому
# это список суффиксов, а не один хост. Список переопределяется `DMU_HITMO_CDN`.
DEFAULT_HITMO_CDN = ("deliciousoranges.com", "deliciouspeaches.com")


def _host_allowed(host: str, known: tuple[str, ...] | list[str]) -> bool:
    return any(host == item or host.endswith("." + item) for item in known)


def allowed_host(
    url: str,
    mirrors: tuple[str, ...] | list[str] = DEFAULT_HITMO_MIRRORS,
    cdn: tuple[str, ...] | list[str] = DEFAULT_HITMO_CDN,
) -> bool:
    """Можно ли проксировать этот адрес. Пустой или кривой URL — нельзя.

    Проверяются и схема, и хост: `http` подделывается прозрачным прокси и DNS,
    а чужой хост превращает сервер в открытый прокси на общем с аудио канале.
    `cdn` — домены, на которые источники редиректят файл (у HitMo их два и они
    разные в разных запросах).
    """
    if not url:
        return False
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").strip(".").lower()
    if not host:
        return False

    known = {YOUTUBE_HOST}
    for mirror in mirrors or ():
        mirror_host = (urlparse(mirror).hostname or "").strip(".").lower()
        if mirror_host:
            known.add(mirror_host)
    for domain in cdn or ():
        domain_host = (urlparse(f"//{domain}").hostname or "").strip(".").lower()
        if domain_host:
            known.add(domain_host)
    return _host_allowed(host, tuple(known))


def has_cyrillic(text: str) -> bool:
    return any("\u0400" <= char <= "\u04ff" for char in text or "")


# Сколько живёт ссылка, если источник срока не назвал. У YouTube `expire` —
# около 6 часов, у HitMo срока нет вовсе; 6 часов — общая осторожная оценка.
DEFAULT_URL_TTL = 6 * 3600
# Запас к `expire`: ссылка не должна умереть, пока трек ещё играет. Источник
# округляет срок до секунды, а прокси тянет поток минутами.
EXPIRY_MARGIN = 60
_SQL_TIME = "%Y-%m-%d %H:%M:%S"


def expires_at(url: str, *, now: dt.datetime | None = None, ttl: int = DEFAULT_URL_TTL) -> str | None:
    """Когда протухнет ссылка, в формате SQLite (`YYYY-MM-DD HH:MM:SS`, UTC).

    YouTube отдаёт срок параметром `expire` (epoch-секунды). Живой срок
    получает запас `EXPIRY_MARGIN`, чтобы ссылка не умирала посреди потока.

    `None` — ссылки уже нет: `expire` в прошлом или это невообразимая дата.
    Сохранять такую как свежую нельзя, иначе трек переразрешается на каждом
    клике, а поток ловит 403. Мусор в `expire` («завтра») — это не «протухло»,
    а «источник срока не назвал»: живём на `ttl`.
    """
    moment = now or _now()
    fallback = (moment + dt.timedelta(seconds=ttl)).strftime(_SQL_TIME)
    raw = parse_qs(urlparse(url).query).get("expire", [""])[0]
    if raw.startswith("-") and raw[1:].isdigit():
        # Отрицательный срок — это не «мусор», а явно протухшая ссылка.
        return None
    if not raw.isdigit():
        return fallback

    try:
        stamp = dt.datetime.fromtimestamp(int(raw), dt.timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError, OSError):
        # Цифры есть, даты нет: переполнение или строка длиннее лимита `int()`.
        return None
    if stamp <= moment:
        return None
    return (stamp + dt.timedelta(seconds=EXPIRY_MARGIN)).strftime(_SQL_TIME)


def provider_order(artist: str, title: str) -> list[str]:
    """С какого источника начинать и кем заканчивать.

    Второй источник пробуется, только если первый ничего приличного не дал:
    сорвать прослушивание из-за капчи на одном сайте незачем.

    HitMo идёт первым **для всех** треков, включая латиницу. Раньше латиница
    шла в YouTube, и это стоило дорого: `yt-dlp` тратит 13–21 с на один поиск,
    а googlevideo отдаёт звук на адрес VPS рывками (замер: 0,06–2,4 МБ/с, то
    есть трек качался минутами). HitMo ищет за 0,4–4 с и отдаёт mp3 с CDN
    ровными ~2 МБ/с. YouTube остаётся запасным: если HitMo промолчал, лучше
    медленно, чем никак. `has_cyrillic` больше не влияет на порядок — порядок
    один, а различия источников решает промах первого.
    """
    return [PROVIDER_HITMO, PROVIDER_YOUTUBE]


# Отбор на HitMo. Здесь — минимальный набор правил, без которого легко
# включить другую песню того же исполнителя: совпадение артиста и названия,
# длительность и предпочтение оригинала без live/remix/cover.
_SPACES = re.compile(r"\s+")
_TOKEN = re.compile(r"\w+", re.UNICODE)


def _tokens(text: str) -> set[str]:
    """Слова названия целиком: «Романс» и «Романсы» — разные токены."""
    return set(_TOKEN.findall((text or "").lower()))


# Название с небольшим уточнением версии («Remastered 2011», «Live»,
# «Alok Remix») — ещё тот же трек. А длинный довесок вроде «Червона калина
# листячко зелене и МАМБЛ» — уже другое произведение: больше двух лишних
# слов не пропускаем.
MAX_TITLE_EXTRA_TOKENS = 2

# Так HitMo называет загрузки, у которых не знает исполнителя.
_UNKNOWN_ARTISTS = frozenset({"неизвестный", "неизвестен", "unknown", "artist"})


def _title_matches(want: set[str], have: set[str]) -> bool:
    """Названия совпали по целым словам: «Романс» и «Романсы» — разные.

    Запрос может быть уточнён пометкой версии («Романс (Live)»), а у
    кандидата допустимо не больше пары лишних слов («Remastered 2011»).
    Длинный довесок в названии — это уже другой трек.
    """
    if not want or not have:
        return False
    if have <= want:
        return True
    return want <= have and len(have - want) <= MAX_TITLE_EXTRA_TOKENS


def _unknown_artist(tokens: set[str]) -> bool:
    """Исполнитель с карточки HitMo неизвестен: пусто или «Неизвестный»."""
    return not tokens or tokens <= _UNKNOWN_ARTISTS


_VARIANT_MARKERS = (
    "live",
    "unreleased",
    "karaoke",
    "караоке",
    "instrumental",
    "минус",
    "минусовк",
    "cover",
    "кавер",
    "remix",
    "slowed",
    "reverb",
    "nightcore",
    "acoustic",
)


def _variant_penalty(want_title: str, want_tokens: set[str], have_tokens: set[str]) -> int:
    """Чужая версия вместо оригинала: live/кавер/ремикс/минус.

    Название может совпадать по словам (`Song [UnreleasedLive]` тоже содержит
    `Song`), но это не тот трек, который просил человек. Если сам запрос
    содержит пометку (`Романс (Live)`), она не штрафуется.
    """
    extra = " ".join(sorted(have_tokens - want_tokens)).casefold()
    wanted = (want_title or "").casefold()
    for marker in _VARIANT_MARKERS:
        if marker in wanted:
            continue
        if marker in extra:
            return 1
    return 0


def pick_hitmo(
    tracks: list["HitmoTrack"], artist: str, title: str, expected_duration: int | None = None
) -> "HitmoTrack | None":
    """Тот же трек из выдачи HitMo: совпали название, исполнитель и длительность.

    Совпадение должно быть точным по словам, а не «похоже»: у одного артиста
    десятки песен, и первая строка выдачи — не всегда нужная. Среди вариантов
    сначала предпочитаем оригинал без пометок live/remix/cover, затем самый
    близкий по длительности, и только потом более старую загрузку: поздние
    перезаливы чаще пережаты, но старый «UnreleasedLive» с разницей в 40 секунд
    оригиналом не является.
    """
    want_title = _tokens(title)
    want_artist = _tokens(artist)
    if not want_title and not want_artist:
        return None

    ranked: list[tuple[int, int, int, int, "HitmoTrack"]] = []
    for track in tracks:
        if not getattr(track, "url", None):
            continue
        have_title = _tokens(getattr(track, "title", ""))
        if want_title and not _title_matches(want_title, have_title):
            continue
        duration = getattr(track, "duration", None)
        exact_title = bool(want_title) and have_title == want_title
        exact_duration = bool(
            expected_duration
            and duration is not None
            and int(duration) == int(expected_duration)
        )
        artist_rank = 0
        if want_artist:
            # Только поле исполнителя: в названии кавер часто пишут «(Сплин
            # cover)», и по склейке чужой кавер проходил как оригинал.
            track_artist = _tokens(getattr(track, "artist", ""))
            if track_artist and want_artist <= track_artist:
                pass
            elif _unknown_artist(track_artist) and exact_title and exact_duration:
                # Исполнитель с карточки неизвестен, но название и длительность
                # совпали точно: лучше оригинал без артиста, чем мешап.
                artist_rank = 1
            else:
                continue
        if expected_duration and duration and abs(duration - expected_duration) > 60:
            continue
        if expected_duration:
            diff = abs(int(duration) - int(expected_duration)) if duration else 999
        else:
            diff = 0
        variant = _variant_penalty(title, want_title, have_title)
        # Без даты — в конец списка: 99999999 больше любой реальной даты.
        ranked.append(
            (
                variant,
                artist_rank,
                diff,
                getattr(track, "date", None) or 99999999,
                track,
            )
        )

    if not ranked:
        return None
    ranked.sort(key=lambda item: item[:4])
    return ranked[0][4]


def parse_ytdlp_url(stdout: str) -> str | None:
    """Первый https-адрес в выводе `yt-dlp -g`.

    Строк может быть несколько (манифест HLS, аудиодорожка) и к ним примешаны
    предупреждения. Берём первый https: он и есть дорожка, которую запросили
    форматом. Не-https не годится — прокси разрешает только https.
    """
    for line in (stdout or "").splitlines():
        candidate = line.strip()
        if candidate.startswith("https://"):
            return candidate
    return None


# --- кэш ссылок и сам добытчик ------------------------------------------------

# Сколько помним неудачу. Чаще, чем раз в пять минут, искать бессмысленно:
# источник либо лежит, либо не знает этот трек, а повтор — это ещё один
# двадцатисекундный всплеск CPU на единственном ядре.
FAILURE_TTL = 300

# Сколько ждём `yt-dlp`. Поиск на YouTube занимает 13–21 с, таймаут — страховка
# от зависшего процесса, а не рабочий режим.
YTDLP_TIMEOUT = 60.0

# Сколько строк выдачи HitMo разбирать. Больше не нужно: отбор идёт по точному
# совпадению, а каждая лишняя строка — это разбор HTML на том же ядре.
HITMO_LIMIT = 8


@dataclass(frozen=True)
class Candidate:
    """Что нашёл источник: адрес и метаданные, без привязки к треку каталога."""

    provider: str
    url: str
    mime: str | None = None
    size: int | None = None
    bitrate: int | None = None


@dataclass(frozen=True)
class Stream:
    """Готовая ссылка на трек: её проксирует сервер, клиенту она не отдаётся."""

    track_id: str
    provider: str
    url: str
    mime: str | None = None
    size: int | None = None
    bitrate: int | None = None
    expires_at: str | None = None


class SourceError(RuntimeError):
    """Ни один источник не дал пригодной ссылки."""


# Неудачи живут в памяти процесса: это не данные, а тормоз перед повтором.
# Ключ — трек, значение — момент, до которого искать не надо.
_FAILURES: dict[str, dt.datetime] = {}

# Словарь трогают потоки запросов. Итерация `items()` без лока рвётся
# `RuntimeError: dictionary changed size during iteration`, если сосед делает
# `pop` — а на 1 vCPU это падение запроса, а не редкая аномалия.
_FAILURES_LOCK = threading.Lock()

# Два независимых клика могут искать HitMo одновременно. Фон допускается
# отдельно и только ДО захвата блокировки конкретного трека.
_HITMO_SLOTS = threading.BoundedSemaphore(2)
_FOREGROUND = 0
_WARM_BUSY = False
_NEXT_WAITERS = 0
# YouTube (`yt-dlp`) — не больше двух процессов одновременно на 2 vCPU: один
# ещё терпимо, десяток конкурирующих подпроцессов вешает сервер.
_YOUTUBE_SEM = threading.Semaphore(2)
# Один и тот же трек в один момент ищет только один поток; второй дождётся и
# возьмёт готовую ссылку или запомненную неудачу.
_TRACK_LOCKS: dict[str, tuple[threading.Lock, int]] = {}
_TRACK_LOCKS_GUARD = threading.Lock()
# Сколько пользовательский клик ждёт чужой поиск. Раньше ждал до 60 с
# (пока yt-dlp не сдастся): два пропуска подряд — и второй трек висел минуту.
# Лучше через 15 с честно сказать «занято», чем держать телефон в тишине.
RESOLVE_WAIT_TIMEOUT = 15.0

# Поколение прогрева: растёт, когда человек нажимает «играть». Фон видит смену
# и бросает остаток очереди — прогревать то, что уже не сыграет, незачем.
_WARM_EPOCH = 0
_WARM_EPOCH_LOCK = threading.Condition()


def warm_epoch() -> int:
    """Текущее поколение прогрева: фон запоминает его на старте и сверяет шаги."""
    with _WARM_EPOCH_LOCK:
        return _WARM_EPOCH


def abandon_warm() -> None:
    """Человек начал играть: очередь прогрева устарела, остаток не нужен."""
    global _WARM_EPOCH
    with _WARM_EPOCH_LOCK:
        _WARM_EPOCH += 1
        _WARM_EPOCH_LOCK.notify_all()


@contextmanager
def _admission(background: bool, upcoming: bool, epoch: int | None):
    """Фон занимает один слот. Очередь плеера опережает подсказки экранов."""
    global _WARM_BUSY, _NEXT_WAITERS, _FOREGROUND
    with _WARM_EPOCH_LOCK:
        if not background:
            _FOREGROUND += 1
        else:
            if epoch is None:
                epoch = _WARM_EPOCH
            _NEXT_WAITERS += int(upcoming)
            _WARM_EPOCH_LOCK.notify_all()
            try:
                available = _WARM_EPOCH_LOCK.wait_for(
                    lambda: epoch != _WARM_EPOCH or (
                        not _FOREGROUND and not _WARM_BUSY and (upcoming or not _NEXT_WAITERS)
                    ),
                    timeout=RESOLVE_WAIT_TIMEOUT,
                )
                if not available or epoch != _WARM_EPOCH:
                    raise SourceError("прогрев отменён")
                _WARM_BUSY = True
            finally:
                _NEXT_WAITERS -= int(upcoming)
                _WARM_EPOCH_LOCK.notify_all()
    try:
        yield
    finally:
        with _WARM_EPOCH_LOCK:
            if background:
                _WARM_BUSY = False
            else:
                _FOREGROUND -= 1
            _WARM_EPOCH_LOCK.notify_all()


def _now() -> dt.datetime:
    """UTC без зоны: SQLite хранит время текстом, сравнение строк — уже UTC."""
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _cached(
    db_path: Path,
    track_id: str,
    moment: dt.datetime,
    mirrors: tuple[str, ...] | list[str],
    cdn: tuple[str, ...] | list[str],
    *,
    providers: tuple[str, ...] | None = None,
) -> Stream | None:
    """Живая ссылка из `source_streams`. Протухшую не отдаём: клиент получит 403.

    `providers` сужает выдачу до заданных источников. Это нужно `/api/source`:
    он отдаёт клиенту только прямую ссылку HitMo, а закэшированная ссылка
    YouTube ему не годится — она привязана к IP сервера.
    """
    stamp = moment.strftime(_SQL_TIME)
    query = (
        "SELECT provider, url, mime, size, bitrate, expires_at FROM source_streams "
        "WHERE track_id = ? AND (expires_at IS NULL OR expires_at > ?)"
    )
    args: list[object] = [track_id, stamp]
    if providers is not None:
        marks = ",".join("?" for _ in providers)
        query += f" AND provider IN ({marks})"
        args.extend(providers)
    query += " ORDER BY last_ok_at DESC, provider"
    with connect(db_path) as conn:
        rows = conn.execute(query, args).fetchall()

    for row in rows:
        # Строка могла остаться от прежнего конфига зеркал: проксировать её нельзя.
        if not allowed_host(row["url"], mirrors, cdn):
            continue
        return Stream(
            track_id=track_id,
            provider=row["provider"],
            url=row["url"],
            mime=row["mime"],
            size=row["size"],
            bitrate=row["bitrate"],
            expires_at=row["expires_at"],
        )
    return None


@contextmanager
def _track_lock(track_id: str):
    """Замок одного трека: одинаковые клики не запускают два поиска."""
    with _TRACK_LOCKS_GUARD:
        entry = _TRACK_LOCKS.get(track_id)
        if entry is None:
            lock = threading.Lock()
            count = 0
        else:
            lock, count = entry
        _TRACK_LOCKS[track_id] = (lock, count + 1)
    try:
        if not lock.acquire(timeout=RESOLVE_WAIT_TIMEOUT):
            raise SourceError("трек занят другим поиском")
        try:
            yield
        finally:
            lock.release()
    finally:
        _release_track_lock(track_id)


def _release_track_lock(track_id: str) -> None:
    with _TRACK_LOCKS_GUARD:
        entry = _TRACK_LOCKS.get(track_id)
        if entry is None:
            return
        held, count = entry
        if count <= 1:
            _TRACK_LOCKS.pop(track_id, None)
        else:
            _TRACK_LOCKS[track_id] = (held, count - 1)


def _search_provider(
    provider: str,
    artist: str,
    title: str,
    expected_duration: int | None,
    *,
    mirrors: tuple[str, ...] | list[str],
    ytdlp_timeout: float,
) -> Candidate | None:
    try:
        if provider == PROVIDER_HITMO:
            return _resolve_hitmo(artist, title, expected_duration, mirrors=mirrors)
        return _resolve_youtube(
            artist, title, expected_duration, timeout=ytdlp_timeout
        )
    except Exception as exc:  # noqa: BLE001 — источник неофициальный, он вправе падать
        # Тип, а не текст: у httpx в тексте полный URL с подписью.
        log.warning("источник %s не ответил: %s", provider, type(exc).__name__)
        return None


def _accept_candidate(
    db_path: Path,
    track_id: str,
    provider: str,
    found: Candidate | None,
    moment: dt.datetime,
    mirrors: tuple[str, ...] | list[str],
    cdn: tuple[str, ...] | list[str],
) -> Stream | None:
    if found is None:
        return None
    # Адрес проверяем до записи: мусор в базе потом попадёт в прокси.
    if not allowed_host(found.url, mirrors, cdn):
        log.warning(
            "источник %s предложил адрес вне allowlist: %s",
            provider,
            urlparse(found.url).hostname,
        )
        return None
    stream = Stream(
        track_id=track_id,
        provider=found.provider,
        url=found.url,
        mime=found.mime,
        size=found.size,
        bitrate=found.bitrate,
        expires_at=expires_at(found.url, now=moment),
    )
    if stream.expires_at is None:
        # Ссылка уже мертва: сохранять её как свежую — значит кормить
        # клиента 403 и переразрешать трек на каждом клике.
        log.warning("источник %s отдал протухшую ссылку", provider)
        return None
    _save(db_path, stream, moment)
    _forget_failure(track_id)
    return stream


def resolve(
    db_path: Path,
    track_id: str,
    artist: str,
    title: str,
    expected_duration: int | None = None,
    *,
    mirrors: tuple[str, ...] | list[str] = DEFAULT_HITMO_MIRRORS,
    cdn: tuple[str, ...] | list[str] = DEFAULT_HITMO_CDN,
    ytdlp_timeout: float = YTDLP_TIMEOUT,
    providers: tuple[str, ...] | None = None,
    now: dt.datetime | None = None,
    background: bool = False,
    upcoming: bool = False,
    epoch: int | None = None,
) -> Stream:
    """Прямая ссылка на аудио: из кэша, иначе поиском по источникам.

    Кэш читается до семафора: повторное прослушивание не должно ждать чужой
    поиск. Внутри семафора кэш проверяется ещё раз — пока ждали, ссылку мог
    положить соседний запрос.

    `mirrors` и `cdn` — зеркала HitMo и домены его CDN из настроек: маршрут
    передаёт их, чтобы список доменов правился через `DMU_HITMO_CDN`, а не
    релизом.

    `providers` ограничивает поиск заданными источниками. `/api/source` просит
    только HitMo: YouTube-ссылку клиенту отдавать нельзя (она привязана к IP
    сервера), поэтому для YouTube он резолвит сам. Неудачу такого узкого поиска
    не запоминаем: иначе промах HitMo на пять минут закрыл бы и полный
    `/api/stream`, где YouTube мог бы сработать.

    Два этапа разведены: HitMo под семафором на два слота, тяжёлый YouTube
    под отдельным семафором (не больше двух `yt-dlp` сразу). Пока один
    пользователь ждёт YouTube, клик другого по HitMo-треку проходит без
    ожидания. Фоновый прогрев греет только HitMo: `yt-dlp` в фоне не спамит.
    """
    moment = now or _now()
    cached = _cached(db_path, track_id, moment, mirrors, cdn, providers=providers)
    if cached is not None:
        return cached

    # Недавняя неудача — это ответ: источник не трогаем, ждём истечения TTL.
    if _recently_failed(track_id, moment):
        raise SourceError(f"трек {track_id} недавно не нашёлся, повтор позже")

    with _admission(background, upcoming, epoch), _track_lock(track_id):
        moment = now or _now()
        cached = _cached(db_path, track_id, moment, mirrors, cdn, providers=providers)
        if cached is not None:
            return cached
        if _recently_failed(track_id, moment):
            raise SourceError(f"трек {track_id} недавно не нашёлся, повтор позже")

        ordered = [
            provider
            for provider in provider_order(artist, title)
            if providers is None or provider in providers
        ]
        if background:
            ordered = [provider for provider in ordered if provider == PROVIDER_HITMO]

        if PROVIDER_HITMO in ordered:
            if not background and not _HITMO_SLOTS.acquire(timeout=RESOLVE_WAIT_TIMEOUT):
                raise SourceError("источник сейчас занят другим поиском")
            try:
                cached = _cached(
                    db_path, track_id, moment, mirrors, cdn, providers=providers
                )
                if cached is not None:
                    return cached
                # Пока стояли в очереди, сосед уже сходил и не нашёл: второй
                # поиск на 1 ядре — ещё двадцать секунд без нового шанса.
                if _recently_failed(track_id, moment):
                    raise SourceError(f"трек {track_id} недавно не нашёлся, повтор позже")
                found = _search_provider(
                    PROVIDER_HITMO,
                    artist,
                    title,
                    expected_duration,
                    mirrors=mirrors,
                    ytdlp_timeout=ytdlp_timeout,
                )
                stream = _accept_candidate(
                    db_path, track_id, PROVIDER_HITMO, found, moment, mirrors, cdn
                )
                if stream is not None:
                    return stream
            finally:
                if not background:
                    _HITMO_SLOTS.release()

        if not background and PROVIDER_YOUTUBE in ordered:
            if not _YOUTUBE_SEM.acquire(timeout=RESOLVE_WAIT_TIMEOUT):
                raise SourceError(
                    "источник сейчас занят другим поиском, попробуй ещё раз через несколько секунд"
                )
            try:
                cached = _cached(
                    db_path, track_id, moment, mirrors, cdn, providers=providers
                )
                if cached is not None:
                    return cached
                if _recently_failed(track_id, moment):
                    raise SourceError(f"трек {track_id} недавно не нашёлся, повтор позже")
                found = _search_provider(
                    PROVIDER_YOUTUBE,
                    artist,
                    title,
                    expected_duration,
                    mirrors=mirrors,
                    ytdlp_timeout=ytdlp_timeout,
                )
                stream = _accept_candidate(
                    db_path, track_id, PROVIDER_YOUTUBE, found, moment, mirrors, cdn
                )
                if stream is not None:
                    return stream
            finally:
                _YOUTUBE_SEM.release()

        # Ни один источник не дал ссылки: помним это пять минут, чтобы не
        # повторять двадцатисекундный поиск на каждый клик. Узкий поиск
        # (`providers`) и фоновый прогрев (он не пробовал YouTube) не
        # запоминаем: их промах не должен закрывать полный `/api/stream`.
        if providers is None and not background:
            _remember_failure(track_id, moment)

    raise SourceError(f"источник для трека {track_id} не найден")


def is_resolving() -> bool:
    """Идёт ли сейчас пользовательский поиск. По этому признаку фон уступает человеку."""
    with _WARM_EPOCH_LOCK:
        return _FOREGROUND > 0


def _recently_failed(track_id: str, moment: dt.datetime) -> bool:
    """Совсем недавно этот трек уже искали и не нашли."""
    with _FAILURES_LOCK:
        until = _FAILURES.get(track_id)
        if until is None:
            return False
        if until <= moment:
            _FAILURES.pop(track_id, None)
            return False
        return True


def _forget_failure(track_id: str) -> None:
    """Забыть неудачу: успешный поиск отменяет запрет на повтор."""
    with _FAILURES_LOCK:
        _FAILURES.pop(track_id, None)


def _remember_failure(track_id: str, moment: dt.datetime) -> None:
    """Запоминает неудачу и заодно убирает выдохшиеся: кэш не растёт вечно."""
    with _FAILURES_LOCK:
        stale = [key for key, until in _FAILURES.items() if until <= moment]
        for key in stale:
            _FAILURES.pop(key, None)
        _FAILURES[track_id] = moment + dt.timedelta(seconds=FAILURE_TTL)


def _save(db_path: Path, stream: Stream, moment: dt.datetime) -> None:
    """Ссылка на провайдера одна: повторный поиск перезаписывает строку."""
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO source_streams(track_id, provider, url, mime, size, bitrate, "
            "expires_at, last_ok_at, last_error) VALUES(?, ?, ?, ?, ?, ?, ?, ?, NULL) "
            "ON CONFLICT(track_id, provider) DO UPDATE SET url = excluded.url, "
            "mime = excluded.mime, size = excluded.size, bitrate = excluded.bitrate, "
            "expires_at = excluded.expires_at, last_ok_at = excluded.last_ok_at, "
            "last_error = NULL",
            (
                stream.track_id,
                stream.provider,
                stream.url,
                stream.mime,
                stream.size,
                stream.bitrate,
                stream.expires_at,
                moment.strftime(_SQL_TIME),
            ),
        )


def invalidate(db_path: Path, track_id: str, provider: str) -> None:
    """Забыть ссылку провайдера: протухшую нельзя отдавать повторно.

    Вызывается, когда источник ответил 403/404/410 на «живую по сроку» ссылку:
    значит срок врёт (или ссылку отозвали), и следующий клик должен искать
    заново, а не получать тот же отказ.
    """
    with connect(db_path) as conn:
        conn.execute(
            "DELETE FROM source_streams WHERE track_id = ? AND provider = ?",
            (track_id, provider),
        )


def _resolve_hitmo(
    artist: str,
    title: str,
    expected_duration: int | None,
    *,
    mirrors: tuple[str, ...] | list[str],
) -> Candidate | None:
    """Поиск на HitMo: разбор разметки живёт в `app/hitmo.py`, не здесь."""
    try:
        tracks = hitmo.search(
            artist, title, mirrors=mirrors or hitmo.DEFAULT_MIRRORS, limit=HITMO_LIMIT
        )
    except Exception as exc:  # noqa: BLE001 — неофициальный источник: капча, 5xx, таймаут
        # Опять только тип: в тексте ошибки httpx бывает полный адрес с подписью.
        log.warning("HitMo недоступен: %s", type(exc).__name__)
        return None

    best = pick_hitmo(tracks, artist, title, expected_duration)
    if best is None or not best.url:
        return None
    return Candidate(
        provider=PROVIDER_HITMO,
        url=best.url,
        mime="audio/mpeg",
        bitrate=getattr(best, "bitrate", None),
    )


def ytdlp_command(query: str) -> list[str]:
    """Команда `yt-dlp`: только адрес (`-g`), без загрузки и без файлов.

    Запрос — поисковый (`ytsearch1:`): канонический id источника сервер не
    хранит, ему нужен результат «первое подходящее». `bestaudio[ext=m4a]`
    первым: AAC играет и в Chrome, и в Android, и в Safari, а ffmpeg на сервере
    нет и не будет — перекодировать нечем.
    """
    return [
        sys.executable,
        "-m",
        "yt_dlp",
        "--no-playlist",
        "--no-warnings",
        "--quiet",
        "--format",
        "bestaudio[ext=m4a]/bestaudio",
        "-g",
        f"ytsearch1:{_SPACES.sub(' ', query or '').strip()}",
    ]


def _run(command: list[str], timeout: float):
    """Подпроцесс без шелла: аргументы списком, сеть и CPU — вне event loop."""
    return subprocess.run(
        command, capture_output=True, text=True, timeout=timeout, check=False
    )


def _resolve_youtube(
    artist: str,
    title: str,
    expected_duration: int | None,
    *,
    timeout: float,
) -> Candidate | None:
    """Ссылка с YouTube: отдельный процесс `yt-dlp -g`, файл не скачивается.

    Длительность здесь не участвует: `-g` её не отдаёт, а гонять `ytsearch` за
    метаданными — это ещё один поиск на том же ядре.
    """
    query = _SPACES.sub(" ", f"{artist} {title}").strip()
    if not query:
        return None

    try:
        done = _run(ytdlp_command(query), timeout)
    except (OSError, TimeoutExpired) as exc:
        # Текст ошибки может содержать полный адрес с подписью — в лог только тип.
        log.warning("yt-dlp не отработал: %s", type(exc).__name__)
        return None

    if done.returncode != 0:
        # stderr тоже грешит полными ссылками: логируем код, а не вывод.
        log.warning("yt-dlp завершился с кодом %s", done.returncode)
        return None

    url = parse_ytdlp_url(done.stdout)
    if url is None:
        log.warning("yt-dlp не вернул ни одного https-адреса")
        return None
    return Candidate(provider=PROVIDER_YOUTUBE, url=url, mime="audio/mp4")
