"""HitMo — второй источник: русские треки, поиск по HTML и прямое mp3.

Зачем нужен: на YouTube матерный трек часто подменён радиоверсией без мата, а на
HitMo лежит именно та копия, что человек слушал. Плюс он дешевле по времени:
поиск по HTML — 0,4–4 с против 13–21 с у `yt-dlp`, а mp3 с его CDN отдаётся
ровными ~2 МБ/с вместо рваных 0,06–2,4 МБ/с с googlevideo. Поэтому сервер
ставит его первым для всех треков, а YouTube оставляет запасным
(`app/sources.provider_order`).

Источник неофициальный: разметка меняется, зеркала отваливаются, капчи бывают.
Живая разметка на 2026-11-15 (`ru.hitmoz.org`, зеркало `ru.hitmox.net`):

    выдача:  <li class="tracks__item track mustoggler"
                 data-musmeta='{"artist":…,"title":…,"url":…,"id":"track-id-…"}'>
               <div class="track__fulltime">03:25</div>
               <a data-nopjax href="/get/music/20250812/Splin_-_Romans_79402154.mp3"
                  class="track__download-btn"></a>

    трек:    <h1 class="p-track-title">Сплин - Романс</h1>
               <option value="//ru.hitmoz.org/get/music/…">MP3 320Kbps, 7.95 Мб</option>
               <a data-nopjax href="//ru.hitmoz.org/get/music/…" class="p-track-download__btn">

Прямая ссылка в разметке не одна: в `data-musmeta.url` часто лежит `/get/cuts/…`
(128 кбит/с), а в `a.track__download-btn` — `/get/music/…` (320 кбит/с). Берём
вторую: она и качественнее, и в её пути есть дата загрузки, по которой видно,
какая копия старше.

Разбор HTML — чистые функции (`parse_search`, `parse_song`), их можно проверять
без сети. Сеть трогают только `search` и `download`.
"""

from __future__ import annotations

import html as html_module
import json
import logging
import os
import re
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urlparse

log = logging.getLogger("dmu.worker.hitmo")

# Зеркала одного и того же сайта. Первое рабочее — то, через которое пошли запросы.
DEFAULT_MIRRORS = ("https://ru.hitmoz.org", "https://ru.hitmox.net")

# Без браузерного UA сайт может ответить заглушкой.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,audio/mpeg;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru,en;q=0.9",
}

# Сколько ждём одну страницу. 20 с было вдвое больше, чем нужно живому зеркалу,
# и превращало «зеркало висит» в «трек не играет 20 секунд». Поиск идёт
# параллельно по зеркалам, а запросов два (артист+трек, потом один трек),
# поэтому потолок поиска — около двух таймаутов; 6 с держат его в 12.
TIMEOUT = 6.0
DOWNLOAD_TIMEOUT = 120.0
# Меньше этого файл — почти наверняка заглушка, а не трек.
MIN_AUDIO_BYTES = 64 * 1024

# Признаки того, что вместо разметки отдали проверку бота.
BLOCK_MARKERS = ("cf-browser-verification", "just a moment", "ddos-guard", "captcha")

_DATE_IN_URL = re.compile(r"/get/music/((?:19|20)\d{2})(\d{2})(\d{2})/")
_BITRATE = re.compile(r"(\d{2,3})\s*[Kk](?:bps|Bps|бпс)")
_CLOCK = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_ID_IN_URL = re.compile(r"_(\d+)\.mp3$")
_CLASS_SPLIT = re.compile(r"\s+")


@dataclass
class HitmoTrack:
    """Один трек из выдачи. Числа уже разобраны, ссылки абсолютные."""

    id: str
    artist: str
    title: str
    duration: int | None = None
    url: str | None = None
    page_url: str | None = None
    date: int | None = None
    bitrate: int | None = None

    def label(self) -> str:
        parts = [f"{self.artist} - {self.title}" if self.artist else self.title]
        if self.duration:
            parts.append(f"{self.duration // 60}:{self.duration % 60:02d}")
        if self.bitrate:
            parts.append(f"{self.bitrate} kbps")
        if self.date:
            parts.append(str(self.date))
        return " | ".join(parts)


# --- чистые помощники ---------------------------------------------------------


def _classes(attrs: dict[str, str | None]) -> set[str]:
    return {part for part in _CLASS_SPLIT.split(attrs.get("class") or "") if part}


def parse_duration(text: str | None) -> int | None:
    """«03:25» → 205, «1:02:03» → 3723. Пусто или мусор → None."""
    if not text:
        return None
    match = _CLOCK.match(text.strip())
    if not match:
        return None
    first, second, third = match.groups()
    if third is None:
        return int(first) * 60 + int(second)
    return int(first) * 3600 + int(second) * 60 + int(third)


def parse_date(url: str | None) -> int | None:
    """Дата загрузки из пути `/get/music/20250812/…` → 20250812.

    У ссылок вида `/get/cuts/…` даты в пути нет — вернётся None.
    """
    if not url:
        return None
    match = _DATE_IN_URL.search(url)
    if not match:
        return None
    year, month, day = match.groups()
    if not (1 <= int(month) <= 12 and 1 <= int(day) <= 31):
        return None
    return int(f"{year}{month}{day}")


def parse_bitrate(text: str | None) -> int | None:
    """«MP3 320Kbps, 7.95 Мб» → 320."""
    if not text:
        return None
    match = _BITRATE.search(text.replace("\xa0", " "))
    return int(match.group(1)) if match else None


def absolute_url(url: str | None, base: str) -> str | None:
    """Ссылка из разметки в абсолютную: вёрстка даёт `/get/…` и `//host/get/…`."""
    if not url:
        return None
    cleaned = html_module.unescape(url.strip())
    if not cleaned:
        return None
    if cleaned.startswith("//"):
        return "https:" + cleaned
    if cleaned.startswith("http://") or cleaned.startswith("https://"):
        return cleaned
    if cleaned.startswith("/"):
        return base.rstrip("/") + cleaned
    return cleaned


def build_queries(artist: str, title: str) -> list[str]:
    """Поиск HitMo буквальный: «без цензуры» в запросе даёт ноль выдачи.

    Поэтому запросов всего два — «артист трек» и, если не нашлось, один трек.
    """
    base = f"{artist} {title}".strip()
    queries = [base] if base else []
    if title.strip() and title.strip() != base:
        queries.append(title.strip())
    return queries


def search_url(mirror: str, query: str) -> str:
    return f"{mirror.rstrip('/')}/search?q={quote(query)}"


def song_url(mirror: str, track_id: str) -> str:
    return f"{mirror.rstrip('/')}/song/{quote(track_id)}"


def looks_blocked(page: str) -> bool:
    """Вместо сайта отдали проверку бота или капчу."""
    lowered = page.lower()
    return any(marker in lowered for marker in BLOCK_MARKERS)


# --- разбор HTML --------------------------------------------------------------


@dataclass
class _Item:
    """Сырые данные одного блока выдачи, ещё без нормализации."""

    musmeta: str | None = None
    musid: str | None = None
    download: str | None = None
    duration_text: str | None = None
    title_text: str | None = None
    artist_text: str | None = None
    page_href: str | None = None


@dataclass
class _Capture:
    tag: str
    target: str
    depth: int = 1
    buffer: list[str] = field(default_factory=list)


class _HitmoParser(HTMLParser):
    """Один проход по странице: и выдача, и карточка трека.

    Классы ищем по точному имени (`track__fulltime` и т.п.), а не по вёрстке
    целиком: если сайт добавит обёртку, разбор не сломается.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[_Item] = []
        self.heading: str | None = None
        self.options: list[tuple[str, str]] = []
        self.download_btn: str | None = None
        # Длительность вне блока трека: карточка без `.tracks__item` тоже её показывает.
        self.page_duration_text: str | None = None
        self._item: _Item | None = None
        self._depth = 0
        self._capture: _Capture | None = None
        self._option_value: str | None = None
        self._option_buffer: list[str] | None = None

    # -- разметка --

    def handle_starttag(self, tag: str, attrs) -> None:
        mapping = {name: value for name, value in attrs}
        classes = _classes(mapping)

        if self._capture is not None and tag == self._capture.tag:
            self._capture.depth += 1

        if tag in ("div", "li"):
            if self._item is None and "tracks__item" in classes:
                self._item = _Item(
                    musmeta=mapping.get("data-musmeta"),
                    musid=mapping.get("data-musid"),
                )
                self._depth = 1
            elif self._item is not None:
                self._depth += 1

        if self._item is not None:
            if tag == "a" and "track__download-btn" in classes and not self._item.download:
                self._item.download = mapping.get("href")
            elif tag == "a" and "track__info-l" in classes and not self._item.page_href:
                self._item.page_href = mapping.get("href")

        if tag == "h1" and "p-track-title" in classes and self.heading is None:
            self._start_capture("h1", "heading")
            return

        if tag == "a" and "p-track-download__btn" in classes and not self.download_btn:
            self.download_btn = mapping.get("href")

        if tag == "option":
            self._option_value = mapping.get("value")
            self._option_buffer = []

        if self._capture is not None:
            return

        if "track__fulltime" in classes:
            self._start_capture(tag, "duration")
        elif "track__title" in classes:
            self._start_capture(tag, "title")
        elif "track__desc" in classes:
            self._start_capture(tag, "artist")

    def handle_endtag(self, tag: str) -> None:
        if self._capture is not None and tag == self._capture.tag:
            self._capture.depth -= 1
            if self._capture.depth == 0:
                self._finish_capture()

        if tag == "option" and self._option_buffer is not None:
            text = " ".join("".join(self._option_buffer).split())
            self.options.append((self._option_value or "", text))
            self._option_value = None
            self._option_buffer = None

        if tag in ("div", "li") and self._item is not None:
            self._depth -= 1
            if self._depth <= 0:
                self.items.append(self._item)
                self._item = None

    def handle_data(self, data: str) -> None:
        if self._capture is not None:
            self._capture.buffer.append(data)
        if self._option_buffer is not None:
            self._option_buffer.append(data)

    # -- накопление текста --

    def _start_capture(self, tag: str, target: str) -> None:
        if self._capture is not None:
            return
        self._capture = _Capture(tag=tag, target=target)

    def _finish_capture(self) -> None:
        assert self._capture is not None
        text = " ".join("".join(self._capture.buffer).split())
        target = self._capture.target
        self._capture = None

        if target == "heading":
            self.heading = text or None
        elif target == "duration" and self._item is None:
            self.page_duration_text = text or None
        elif self._item is None:
            return
        elif target == "duration" and not self._item.duration_text:
            self._item.duration_text = text or None
        elif target == "title" and not self._item.title_text:
            self._item.title_text = text or None
        elif target == "artist" and not self._item.artist_text:
            self._item.artist_text = text or None


def _decode_musmeta(raw: str | None) -> dict:
    """`data-musmeta` — JSON в одинарных кавычках атрибута; ломается молча."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _track_from_item(item: _Item, base: str) -> HitmoTrack | None:
    meta = _decode_musmeta(item.musmeta)
    title = (meta.get("title") or item.title_text or "").strip()
    artist = (meta.get("artist") or item.artist_text or "").strip()
    if not title and not artist:
        return None

    # /get/music/… (320 кбит/с) важнее /get/cuts/… (128): и качество, и дата в пути.
    url = absolute_url(item.download, base) or absolute_url(meta.get("url"), base)
    page = absolute_url(item.page_href, base)

    track_id = str(meta.get("id") or item.musid or "").strip()
    if track_id.startswith("track-id-"):
        track_id = track_id[len("track-id-") :]
    if not track_id:
        match = _ID_IN_URL.search(url or page or "")
        track_id = match.group(1) if match else (url or title)

    return HitmoTrack(
        id=track_id,
        artist=artist,
        title=title,
        duration=parse_duration(item.duration_text),
        url=url,
        page_url=page,
        date=parse_date(url),
    )


def parse_search(page: str, base: str = DEFAULT_MIRRORS[0]) -> list[HitmoTrack]:
    """Треки из выдачи `/search?q=…`. Пустой список — ничего не нашли."""
    parser = _HitmoParser()
    parser.feed(page)
    parser.close()

    tracks: list[HitmoTrack] = []
    for item in parser.items:
        track = _track_from_item(item, base)
        if track is None:
            continue
        if not track.page_url and track.id.isdigit():
            track.page_url = song_url(base, track.id)
        tracks.append(track)
    return tracks


def _main_item(items: list[_Item], page_href: str | None) -> _Item | None:
    """Блок основного трека: на карточке он совпадает по id с адресом `/song/<id>`."""
    if not items:
        return None
    match = re.search(r"/song/(\d+)", page_href or "")
    if match:
        wanted = match.group(1)
        for item in items:
            item_id = (item.musid or "").removeprefix("track-id-")
            if item_id == wanted:
                return item
    return items[0]


def parse_song(
    page: str, base: str = DEFAULT_MIRRORS[0], page_href: str | None = None
) -> HitmoTrack | None:
    """Карточка трека: ссылка на mp3, длительность и битрейт.

    Основные данные берём из блока `.tracks__item`, но подстраховываемся
    кнопкой `.p-track-download__btn`, списком `<option>` и заголовком `<h1>`:
    если сайт уберёт musmeta, карточка всё равно разберётся.

    `page_href` — адрес самой карточки. По нему выбирается нужный блок, если
    перед основным треком в разметку попали блоки из рекомендаций.
    """
    parser = _HitmoParser()
    parser.feed(page)
    parser.close()

    item = _main_item(parser.items, page_href)
    track = _track_from_item(item, base) if item is not None else None

    best_option: str | None = None
    best_bitrate: int | None = None
    for value, label in parser.options:
        bitrate = parse_bitrate(label)
        if value and (best_option is None or (bitrate or 0) > (best_bitrate or 0)):
            best_option = value
            best_bitrate = bitrate

    url = (
        absolute_url(parser.download_btn, base)
        or absolute_url(best_option, base)
        or (track.url if track else None)
    )
    if url is None:
        return None

    heading = (parser.heading or "").strip()
    heading_artist, heading_title = _split_heading(heading)

    if track is None:
        track = HitmoTrack(id="", artist=heading_artist, title=heading_title or heading)
    else:
        track.artist = track.artist or heading_artist
        track.title = track.title or heading_title

    track.url = url
    track.date = track.date or parse_date(url)
    track.bitrate = track.bitrate or best_bitrate
    track.duration = track.duration or parse_duration(parser.page_duration_text)
    if not track.id:
        match = _ID_IN_URL.search(url)
        track.id = match.group(1) if match else url
    return track


def _split_heading(heading: str) -> tuple[str, str]:
    """«Сплин - Романс» → («Сплин», «Романс»). Без разделителя — только название."""
    for separator in (" - ", " – ", " — "):
        if separator in heading:
            artist, title = heading.split(separator, 1)
            return artist.strip(), title.strip()
    return "", heading


# --- сеть ---------------------------------------------------------------------


class HitmoError(RuntimeError):
    """Источник ответил, но пригодного файла не отдал."""


def _get(client, url: str, params: dict | None = None) -> str:
    response = client.get(url, params=params)
    response.raise_for_status()
    text = response.text
    if not text.strip():
        raise HitmoError("пустой ответ")
    return text


def fetch_song(page_url: str, base: str = DEFAULT_MIRRORS[0], client=None) -> HitmoTrack | None:
    """Карточка трека по адресу `/song/<id>`.

    Нужна, когда в выдаче нет прямой ссылки: длительность и mp3 живут на странице.
    """
    import httpx

    own_client = client is None
    if own_client:
        client = httpx.Client(headers=HEADERS, timeout=TIMEOUT, follow_redirects=True)
    try:
        page = _get(client, page_url)
    finally:
        if own_client:
            client.close()
    return parse_song(page, base, page_href=page_url)


def _fill_missing(client, tracks: list[HitmoTrack], base: str, limit: int = 3) -> None:
    """Дозапрашивает карточки для треков без прямой ссылки. Не больше `limit` штук.

    В выдаче ссылка есть почти всегда, но если сайт её спрятал — добираем со
    страницы трека. Тихо: страница может не открыться, это не повод терять выдачу.
    """
    used = 0
    for track in tracks:
        if track.url or not track.page_url:
            continue
        if used >= limit:
            break
        used += 1
        try:
            page = _get(client, track.page_url)
        except Exception as exc:  # noqa: BLE001 — карточка не открылась, идём дальше
            log.warning("hitmo: карточка %s не открылась: %s", track.page_url, exc)
            continue
        detail = parse_song(page, base, page_href=track.page_url)
        if detail is None:
            continue
        track.url = detail.url
        track.duration = track.duration or detail.duration
        track.bitrate = track.bitrate or detail.bitrate
        track.date = track.date or detail.date


_HITMO_CLIENT = None


def _shared_client():
    """Общий sync-клиент HitMo на процесс (httpx.Client потокобезопасен).

    НЕ закрываем его после использования: `_race_mirrors` гасит пул зеркал без
    ожидания, и проигравший поток ещё пишет в сокет. Закрытие клиента под ним
    освобождало fd, который тут же забирал SQLite (`PRAGMA journal_mode=WAL`
    открывает файл), и TLS-байты дописывались в `dmu.db` — инцидент
    «file is not a database» 2026-12-08 (`Bad file descriptor` на hitmo).
    """
    global _HITMO_CLIENT
    if _HITMO_CLIENT is None:
        import httpx
        _HITMO_CLIENT = httpx.Client(headers=HEADERS, timeout=TIMEOUT, follow_redirects=True)
    return _HITMO_CLIENT


def search(
    artist: str,
    title: str,
    mirrors: tuple[str, ...] | list[str] = DEFAULT_MIRRORS,
    limit: int = 8,
    client=None,
) -> list[HitmoTrack]:
    """Ищет треки на первом живом зеркале. Пусто — ничего приличного нет.

    Ошибка зеркала (нет DNS, таймаут, 5xx, капча) — переходим к следующему:
    зеркала потому и зеркала. `client` нужен только тестам: без него создаётся
    обычный httpx-клиент и закрывается здесь же.

    Зеркала опрашиваются **одновременно**, а не по очереди: одно из них
    регулярно висит до таймаута (замер: «The Weeknd — Blinding Lights» ждал
    20 с на первом зеркале), и живое второе всё это время простаивало. Порядок
    по-прежнему значит приоритет: выигрывает первое по списку, если оба
    ответили, но ждём мы быстрейший ответ, а не самый уважаемый.
    """
    import httpx

    queries = build_queries(artist, title)
    if not queries:
        return []

    own_client = client is None
    if own_client:
        client = _shared_client()
    try:
        mirror_list = list(mirrors or DEFAULT_MIRRORS)
        for query in queries:
            found = _race_mirrors(client, mirror_list, query, limit)
            if found is not None:
                mirror, tracks = found
                _fill_missing(client, tracks, mirror)
                log.info("hitmo: %s дал %d треков на «%s»", mirror, len(tracks), query)
                return tracks
    finally:
        # Общий клиент НЕ закрываем — он живёт на процесс. Закрытие под ещё
        # работающим потоком зеркала освобождало fd, его забирал SQLite,
        # и TLS-байты писались в `dmu.db` (инцидент 2026-12-08).
        pass
    return []


def _search_page(client, mirror: str, query: str, limit: int) -> list[HitmoTrack] | None:
    """Выдача одного зеркала. `[]` — страница живая, но треков нет.

    `None` — зеркало не годится (ошибка, капча, незнакомая разметка): тогда
    ответ ничего не говорит о наличии трека и очередь за ним не закрывается.
    """
    try:
        page = _get(client, search_url(mirror, query))
    except Exception as exc:  # noqa: BLE001 — любое зеркало может отвалиться
        log.warning("hitmo %s не ответил: %s", mirror, exc)
        return []
    if looks_blocked(page):
        log.warning("hitmo %s отдал проверку бота", mirror)
        return []
    tracks = parse_search(page, mirror)[:limit]
    if not tracks and "tracks__item" in page:
        log.warning("hitmo %s: разметка не разобралась, проверьте парсер", mirror)
    return tracks


def _race_mirrors(
    client, mirrors: list[str], query: str, limit: int
) -> tuple[str, list[HitmoTrack]] | None:
    """Первый ответ с треками среди зеркал. Никто не ответил — `None`.

    Быстрое зеркало не ждёт медленное: как только треки есть, поиск
    заканчивается. Порядок в `mirrors` решает лишь между теми ответами, что уже
    пришли, — так список зеркал остаётся настройкой приоритета, а не гонкой
    случайностей.
    """
    if not mirrors:
        return None
    if len(mirrors) == 1:
        tracks = _search_page(client, mirrors[0], query, limit)
        return (mirrors[0], tracks) if tracks else None

    by_mirror: dict[str, list[HitmoTrack] | None] = {}
    pending: set[Future] = set()
    pool = ThreadPoolExecutor(max_workers=len(mirrors))
    try:
        futures = {
            pool.submit(_search_page, client, mirror, query, limit): mirror
            for mirror in mirrors
        }
        pending = set(futures)
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                by_mirror[futures[future]] = future.result()
            # Кто-то уже дал треки: ждать остальных незачем, но зеркало
            # с более высоким приоритетом всё равно решает.
            for mirror in mirrors:
                if by_mirror.get(mirror):
                    return mirror, by_mirror[mirror] or []
            if all(by_mirror.get(mirror) is not None for mirror in mirrors):
                return None
        return None
    finally:
        for future in pending:
            future.cancel()
        pool.shutdown(wait=False, cancel_futures=True)


def download(url: str, destination: Path) -> tuple[Path, str, str]:
    """Качает mp3 и возвращает (путь, суффикс, content-type).

    Пишем в `.part` и переносим `os.replace`: недокачанный файл не должен
    оказаться на месте готового трека.
    """
    import httpx

    if not url:
        raise HitmoError("у трека нет прямой ссылки на mp3")

    suffix = Path(urlparse(url).path).suffix.lstrip(".").lower() or "mp3"
    destination.parent.mkdir(parents=True, exist_ok=True)
    target = destination.with_suffix(f".{suffix}")
    part = target.with_suffix(target.suffix + ".part")

    content_type = "audio/mpeg"
    try:
        with httpx.stream(
            "GET", url, headers=HEADERS, timeout=DOWNLOAD_TIMEOUT, follow_redirects=True
        ) as response:
            response.raise_for_status()
            raw_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
            if raw_type.startswith("audio/"):
                content_type = raw_type
            elif raw_type.startswith("text/") or raw_type.endswith("html"):
                raise HitmoError(f"вместо аудио пришла страница ({raw_type})")

            with part.open("wb") as handle:
                for chunk in response.iter_bytes(64 * 1024):
                    handle.write(chunk)
    except Exception:
        part.unlink(missing_ok=True)
        raise

    size = part.stat().st_size
    if size < MIN_AUDIO_BYTES:
        part.unlink(missing_ok=True)
        raise HitmoError(f"файл подозрительно мал: {size} байт")
    with part.open("rb") as handle:
        if handle.read(1) == b"<":
            part.unlink(missing_ok=True)
            raise HitmoError("вместо аудио пришла разметка")

    os.replace(part, target)
    log.info("hitmo: скачано %s (%d байт)", target, size)
    return target, suffix, content_type
