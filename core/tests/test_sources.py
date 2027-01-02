"""Серверный добытчик прямой ссылки на аудио: `app/sources.py`.

Тесты держат ровно то, что нельзя проверить руками на 1 vCPU: порядок источников,
allowlist хостов, срок годности ссылки, отбор на HitMo, разбор вывода `yt-dlp`
и поведение кэша (живая ссылка, сохранение, кэш неудачи, сериализация поиска).

Сеть здесь не трогается вообще: `_resolve_hitmo` и `_resolve_youtube`
подменяются, `app.hitmo.search` — тоже. Живой прогон — отдельным smoke.
"""

from __future__ import annotations

import datetime as dt
import logging
import sys
import threading
import time
from pathlib import Path
from subprocess import TimeoutExpired

import pytest

from app import sources
from app.db import connect, init_db


@pytest.fixture()
def db(tmp_path, monkeypatch) -> Path:
    """База со свежей схемой и двумя треками: `source_streams` ссылается на `tracks`."""
    path = tmp_path / "dmu.db"
    init_db(path)
    with connect(path) as conn:
        conn.execute("INSERT INTO artists(id, name) VALUES('ar_1', 'Сплин')")
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) VALUES('tr_1', 'ar_1', 'Романс', 205)"
        )
        conn.execute(
            "INSERT INTO tracks(id, artist_id, title, duration) VALUES('tr_2', 'ar_1', 'Выхода нет', 200)"
        )
    # Кэш неудач живёт в памяти процесса: каждому тесту — свой, пустой.
    monkeypatch.setattr(sources, "_FAILURES", {}, raising=False)
    return path


# --- 1. порядок источников ----------------------------------------------------


def test_provider_order():
    """HitMo — первый для всех, YouTube — запасной.

    Раньше латиница шла в YouTube первым. Замер 2026-12-01: `yt-dlp` — 13–21 с
    на поиск, а googlevideo отдаёт звук адресу VPS рывками (0,06–2,4 МБ/с),
    поэтому треки не докачивались. HitMo: 0,4–4 с поиска и ровные ~2 МБ/с.
    Кириллица была первой и раньше — там причина прежняя: матерный трек на
    YouTube подменён радиоверсией (decisions.md, решение 16).
    """
    assert sources.provider_order("Сплин", "Романс") == [
        sources.PROVIDER_HITMO,
        sources.PROVIDER_YOUTUBE,
    ]
    assert sources.provider_order("Rammstein", "Sonne") == [
        sources.PROVIDER_HITMO,
        sources.PROVIDER_YOUTUBE,
    ]
    assert sources.provider_order("", "") == [
        sources.PROVIDER_HITMO,
        sources.PROVIDER_YOUTUBE,
    ]


# --- 2. allowlist хостов ------------------------------------------------------


def test_allowed_host():
    """Сервер не открытый прокси: только https и известные домены."""
    assert sources.allowed_host("https://rr3---sn-4g5e6nez.googlevideo.com/videoplayback?expire=1")
    assert sources.allowed_host("https://ru.hitmoz.org/get/music/20250812/splin.mp3")
    assert sources.allowed_host("https://ru.hitmox.net/get/music/20250812/splin.mp3")

    # Схема: только https, иначе тот же хост подделывается прозрачным прокси.
    assert not sources.allowed_host("http://rr3---sn-4g5e6nez.googlevideo.com/videoplayback")
    assert not sources.allowed_host("ftp://ru.hitmoz.org/get/music/1.mp3")

    # Чужой хост и хитрости с суффиксом/учёткой.
    assert not sources.allowed_host("https://evil.example/x.mp3")
    assert not sources.allowed_host("https://googlevideo.com.evil.example/x.mp3")
    assert not sources.allowed_host("https://notgooglevideo.com/x.mp3")
    assert not sources.allowed_host("https://ru.hitmoz.org@evil.example/x.mp3")
    assert not sources.allowed_host("")

    # Список зеркал приходит из конфигурации, а не только из константы.
    assert sources.allowed_host("https://mirror.local/get/x.mp3", mirrors=("https://mirror.local",))
    assert not sources.allowed_host("https://ru.hitmoz.org/x.mp3", mirrors=("https://mirror.local",))


# --- дефект 1: CDN HitMo ------------------------------------------------------


def test_allowed_host_hitmo_cdn():
    """HitMo отдаёт mp3 через 302 на `cdn*.delicious*`, а не со своего хоста.

    Домен CDN меняется от запроса к запросу (oranges/peaches), поэтому это
    список суффиксов, а не один хост. Иначе живой HitMo всегда «вне allowlist».
    """
    assert sources.allowed_host("https://cdn12.deliciousoranges.com/get/music/2025/x.mp3")
    assert sources.allowed_host("https://s3.deliciouspeaches.com/get/music/2025/x.mp3")

    # Дефис и точка — границы домена: `evil-deliciousoranges.com` не поддомен.
    assert not sources.allowed_host("https://evil-deliciousoranges.com/x.mp3")
    assert not sources.allowed_host("https://deliciousoranges.com.evil.com/x.mp3")
    assert not sources.allowed_host("http://cdn12.deliciousoranges.com/x.mp3")

    # Список CDN конфигурируемый, как и зеркала.
    assert not sources.allowed_host(
        "https://cdn12.deliciousoranges.com/x.mp3", cdn=("cdn.example",)
    )
    assert sources.allowed_host("https://cdn.example/x.mp3", cdn=("cdn.example",))


def test_settings_read_hitmo_cdn(monkeypatch):
    """`DMU_HITMO_CDN` — список доменов через запятую; пусто — значения по умолчанию."""
    from app import config

    monkeypatch.setenv("DMU_HITMO_CDN", "cdn.one, CDN.TWO ,,")
    assert config.load_settings().hitmo_cdn == ("cdn.one", "cdn.two")

    monkeypatch.delenv("DMU_HITMO_CDN")
    assert config.load_settings().hitmo_cdn == sources.DEFAULT_HITMO_CDN


def test_settings_read_hitmo_mirrors(monkeypatch):
    """`DMU_HITMO_MIRRORS` — зеркала HitMo; пусто или не задано — дефолт."""
    from app import config

    monkeypatch.setenv("DMU_HITMO_MIRRORS", "https://mirror.one, https://MIRROR.two ")
    assert config.load_settings().hitmo_mirrors == ("https://mirror.one", "https://mirror.two")

    # Пустая переменная — это не «нет зеркал»: иначе HitMo перестал бы работать.
    monkeypatch.setenv("DMU_HITMO_MIRRORS", "")
    assert config.load_settings().hitmo_mirrors == sources.DEFAULT_HITMO_MIRRORS

    monkeypatch.delenv("DMU_HITMO_MIRRORS")
    assert config.load_settings().hitmo_mirrors == sources.DEFAULT_HITMO_MIRRORS


def test_resolve_accepts_hitmo_cdn_url(db, monkeypatch):
    """Ссылка с CDN HitMo доходит до кэша: иначе живой источник бесполезен."""
    cdn_url = "https://cdn12.deliciousoranges.com/get/music/2025/splin.mp3"
    monkeypatch.setattr(
        sources,
        "_resolve_hitmo",
        lambda *a, **k: sources.Candidate(provider=sources.PROVIDER_HITMO, url=cdn_url, mime="audio/mpeg"),
    )
    monkeypatch.setattr(sources, "_resolve_youtube", lambda *a, **k: None)

    stream = sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=dt.datetime(2026, 11, 21, 12, 0, 0))
    assert stream.url == cdn_url

    # И из кэша она тоже отдаётся, а не отбрасывается как «чужой хост».
    monkeypatch.setattr(sources, "_resolve_hitmo", _no_search)
    again = sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=dt.datetime(2026, 11, 21, 13, 0, 0))
    assert again.url == cdn_url


def test_resolve_uses_configured_cdn(db, monkeypatch):
    """`DMU_HITMO_CDN` не мёртвый: список доходит и до поиска, и до чтения кэша.

    Маршрут партии 2 передаст сюда `settings.hitmo_cdn`; если параметр не
    доедет до `allowed_host`, любой настроенный домен будет отклонён.
    """
    custom = "https://media.example-cdn.test/music/2025/splin.mp3"
    cdn = ("example-cdn.test",)
    now = dt.datetime(2026, 11, 21, 12, 0, 0)

    monkeypatch.setattr(
        sources,
        "_resolve_hitmo",
        lambda *a, **k: sources.Candidate(provider=sources.PROVIDER_HITMO, url=custom, mime="audio/mpeg"),
    )
    monkeypatch.setattr(sources, "_resolve_youtube", lambda *a, **k: None)

    # Дефолтный allowlist этот домен не знает — честный отказ.
    with pytest.raises(sources.SourceError):
        sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now)

    sources._FAILURES.clear()
    stream = sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now, cdn=cdn)
    assert stream.url == custom

    # Кэш читается тем же списком: иначе второй клик снова полезет в поиск.
    monkeypatch.setattr(sources, "_resolve_hitmo", _no_search)
    later = now + dt.timedelta(minutes=1)
    assert sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=later, cdn=cdn).url == custom

    # А с дефолтным списком строка из кэша не отдаётся как «свой» адрес.
    monkeypatch.setattr(sources, "_resolve_hitmo", lambda *a, **k: None)
    sources._FAILURES.clear()
    with pytest.raises(sources.SourceError):
        sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=later)


# --- 3. срок годности ссылки --------------------------------------------------


def test_expiry_from_url():
    """`expire` из адреса — истина; без него живём на дефолтном TTL."""
    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    expire = int(dt.datetime(2026, 11, 21, 18, 0, 0, tzinfo=dt.timezone.utc).timestamp())
    url = f"https://rr1---sn-abc.googlevideo.com/videoplayback?expire={expire}&itag=140"
    # Плюс запас: ссылка не должна протухнуть, пока трек ещё играет.
    assert sources.expires_at(url, now=now) == "2026-11-21 18:01:00"

    # HitMo срока не отдаёт: ссылка считается живой дефолтные 6 часов.
    hitmo_url = "https://ru.hitmoz.org/get/music/20250812/splin.mp3"
    assert sources.expires_at(hitmo_url, now=now) == "2026-11-21 18:00:00"

    # Мусор в `expire` не должен превращаться в «бессрочную» ссылку.
    assert sources.expires_at("https://ru.hitmoz.org/x.mp3?expire=завтра", now=now) == "2026-11-21 18:00:00"


def test_expiry_rejects_dead_and_broken_expire():
    """Протухший и невообразимый `expire` — это «ссылки нет», а не 500 и не кэш."""
    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    past = int(dt.datetime(2026, 11, 21, 11, 0, 0, tzinfo=dt.timezone.utc).timestamp())
    assert sources.expires_at(f"https://rr1.googlevideo.com/x?expire={past}", now=now) is None

    # Переполнение времени: 20 девяток — валидное число, но не дата.
    huge = "https://rr1.googlevideo.com/x?expire=99999999999999999999"
    assert sources.expires_at(huge, now=now) is None

    # Строка длиннее лимита int() — тоже не дата.
    longer = "https://rr1.googlevideo.com/x?expire=" + "9" * 5000
    assert sources.expires_at(longer, now=now) is None


def test_expiry_rejects_negative_expire():
    """`expire=-1` — это протухшая ссылка, а не «источник срока не назвал»."""
    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    assert sources.expires_at("https://rr1.googlevideo.com/x?expire=-1", now=now) is None
    assert sources.expires_at("https://rr1.googlevideo.com/x?expire=-1795000000", now=now) is None


def test_resolve_skips_dead_url(db, monkeypatch):
    """Мёртвая ссылка не сохраняется: пробуем следующий источник, а не 500."""
    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    past = int(dt.datetime(2026, 11, 21, 11, 0, 0, tzinfo=dt.timezone.utc).timestamp())
    dead = f"https://rr1---sn-abc.googlevideo.com/videoplayback?expire={past}"
    alive = "https://ru.hitmoz.org/get/music/20250812/splin.mp3"

    # Латиница: первым идёт YouTube и отдаёт протухший адрес.
    monkeypatch.setattr(
        sources,
        "_resolve_youtube",
        lambda *a, **k: sources.Candidate(provider=sources.PROVIDER_YOUTUBE, url=dead),
    )
    monkeypatch.setattr(
        sources,
        "_resolve_hitmo",
        lambda *a, **k: sources.Candidate(provider=sources.PROVIDER_HITMO, url=alive),
    )

    stream = sources.resolve(db, "tr_1", "Rammstein", "Sonne", 200, now=now)
    assert stream.url == alive
    assert stream.provider == sources.PROVIDER_HITMO

    # То же с переполнением: не 500, а переход к следующему источнику.
    huge = "https://rr1---sn-abc.googlevideo.com/videoplayback?expire=99999999999999999999"
    monkeypatch.setattr(
        sources,
        "_resolve_youtube",
        lambda *a, **k: sources.Candidate(provider=sources.PROVIDER_YOUTUBE, url=huge),
    )
    sources._FAILURES.clear()
    stream = sources.resolve(db, "tr_2", "Rammstein", "Sonne", 200, now=now)
    assert stream.url == alive


# --- дефекты 3 и 5: проверки неудачи и кэша внутри лока ------------------------


def test_failure_is_checked_inside_lock(db, monkeypatch):
    """Два клика по одному ненайденному треку — один поиск, а не два.

    Проверка неудачи до семафора не спасает: оба запроса проходят её раньше,
    чем первый успевает записать отказ. Второй должен увидеть отказ уже в локе,
    иначе на 1 ядре это двадцатисекундный поиск дважды.
    """
    calls: list[str] = []
    guard = threading.Lock()

    def slow_miss(*args, **kwargs):
        with guard:
            calls.append("search")
        time.sleep(0.1)
        return None

    monkeypatch.setattr(sources, "_resolve_hitmo", slow_miss)
    monkeypatch.setattr(sources, "_resolve_youtube", slow_miss)

    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    start = threading.Barrier(2)
    outcomes: list[str] = []

    def worker() -> None:
        start.wait()
        try:
            sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now)
            outcomes.append("ok")
        except sources.SourceError:
            outcomes.append("error")

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    # Два провайдера у одного поиска, а не четыре у двух.
    assert len(calls) == 2
    assert outcomes == ["error", "error"]


def test_slow_youtube_search_does_not_block_hitmo_for_another_track(db, monkeypatch):
    """Пока один пользователь ждёт `yt-dlp` (до минуты), клик другого по
    треку, который есть на HitMo, не должен ждать его и тем более падать по
    таймауту «источник занят»."""
    youtube_started = threading.Event()
    release = threading.Event()

    def fake_hitmo(artist, title, *args, **kwargs):
        if title == "Нет на хитмо":
            return None
        return sources.Candidate(provider=sources.PROVIDER_HITMO, url=HITMO_URL)

    def fake_youtube(artist, title, *args, **kwargs):
        youtube_started.set()
        release.wait(timeout=5)
        return None

    monkeypatch.setattr(sources, "_resolve_hitmo", fake_hitmo)
    monkeypatch.setattr(sources, "_resolve_youtube", fake_youtube)
    now = dt.datetime(2026, 11, 21, 12, 0, 0)

    slow = threading.Thread(
        target=lambda: _swallow(
            sources.resolve, db, "tr_1", "Артист", "Нет на хитмо", 205, now=now
        )
    )
    slow.start()
    try:
        assert youtube_started.wait(timeout=2), "медленный YouTube-поиск не начался"
        began = time.monotonic()
        stream = sources.resolve(db, "tr_2", "Артист", "Выхода нет", 200, now=now)
        elapsed = time.monotonic() - began
        assert stream.url == HITMO_URL
        assert elapsed < 1.0, "HitMo-поиск ждал чужой YouTube-поиск"
    finally:
        release.set()
        slow.join(timeout=5)


def _swallow(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except Exception:
        return None


def test_foreground_click_does_not_wait_for_background_warm(db, monkeypatch):
    """Долгий фоновый поиск (yt-dlp до 60 с) не должен блокировать клик человека."""
    started = threading.Event()
    release = threading.Event()

    def fake_hitmo(artist, title, *args, **kwargs):
        if title == "Романс":
            started.set()
            release.wait(timeout=5)
        return sources.Candidate(provider=sources.PROVIDER_HITMO, url=HITMO_URL)

    monkeypatch.setattr(sources, "_resolve_hitmo", fake_hitmo)
    monkeypatch.setattr(sources, "_resolve_youtube", lambda *a, **k: None)
    now = dt.datetime(2026, 11, 21, 12, 0, 0)

    background = threading.Thread(
        target=lambda: sources.resolve(
            db, "tr_1", "Сплин", "Романс", 205, now=now, background=True
        )
    )
    background.start()
    try:
        assert started.wait(timeout=2), "фоновый поиск должен был начаться"
        began = time.monotonic()
        stream = sources.resolve(db, "tr_2", "Сплин", "Выхода нет", 200, now=now)
        elapsed = time.monotonic() - began
        assert stream.url == HITMO_URL
        assert elapsed < 1.0, "пользовательский поиск ждал фоновую блокировку"
    finally:
        release.set()
        background.join(timeout=5)


def test_foreground_gives_up_instead_of_waiting_minute(db, monkeypatch):
    """Второй клик не висит за первым весь yt-dlp-таймаут: ждёт лимит и говорит «занято»."""
    monkeypatch.setattr(sources, "RESOLVE_WAIT_TIMEOUT", 0.05)
    monkeypatch.setattr(sources, "_resolve_hitmo", lambda *a, **k: None)
    monkeypatch.setattr(sources, "_resolve_youtube", lambda *a, **k: None)
    now = dt.datetime(2026, 11, 21, 12, 0, 0)

    with sources._HITMO_SLOTS, sources._HITMO_SLOTS:
        began = time.monotonic()
        with pytest.raises(sources.SourceError, match="занят"):
            sources.resolve(db, "tr_2", "Сплин", "Выхода нет", 200, now=now)
        elapsed = time.monotonic() - began

    assert elapsed < 1.0, "второй поиск ждал дольше лимита"
    # Отказ «занято» не должен запоминаться как «трек не нашёлся»:
    # как только лок свободен, тот же трек ищется снова.
    with sources._HITMO_SLOTS, sources._HITMO_SLOTS:
        assert not sources._recently_failed("tr_2", now)


def test_cache_is_rechecked_inside_lock(db, monkeypatch):
    """Пока второй ждал семафор, первый уже нашёл: второй берёт из кэша.

    Без повторной проверки внутри лока один трек ищется дважды подряд — это
    лишние двадцать секунд CPU на единственном ядре.
    """
    calls: list[str] = []
    guard = threading.Lock()

    def slow_hit(*args, **kwargs):
        with guard:
            calls.append("search")
        time.sleep(0.15)
        return sources.Candidate(provider=sources.PROVIDER_HITMO, url=HITMO_URL, mime="audio/mpeg")

    monkeypatch.setattr(sources, "_resolve_hitmo", slow_hit)
    monkeypatch.setattr(sources, "_resolve_youtube", slow_hit)

    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    start = threading.Barrier(2)
    urls: list[str] = []

    def worker() -> None:
        start.wait()
        urls.append(sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now).url)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert len(calls) == 1
    assert urls == [HITMO_URL, HITMO_URL]


# --- 4. отбор на HitMo --------------------------------------------------------


def _hitmo_track(track_id: str, artist: str, title: str, **kwargs):
    from app.hitmo import HitmoTrack

    return HitmoTrack(id=track_id, artist=artist, title=title, **kwargs)


def test_pick_hitmo():
    """Из выдачи берётся тот же трек, а не первый попавшийся.

    На HitMo один трек лежит десятками загрузок: без отбора легко включить
    кавер или вообще другую песню того же исполнителя.
    """
    tracks = [
        _hitmo_track("2", "Сплин", "Выхода нет", url="https://ru.hitmoz.org/get/music/2020/a.mp3"),
        _hitmo_track("3", "Кавер-бэнд", "Романс", url="https://ru.hitmoz.org/get/music/2021/b.mp3"),
        _hitmo_track(
            "1",
            "Сплин",
            "Романс",
            url="https://ru.hitmoz.org/get/music/20150101/c.mp3",
            duration=205,
            date=20150101,
        ),
    ]

    picked = sources.pick_hitmo(tracks, "Сплин", "Романс", 205)
    assert picked is not None
    assert picked.id == "1"

    # Совпадений нет — честный None, а не «хоть что-нибудь».
    assert sources.pick_hitmo(tracks[:2], "Сплин", "Романс", 205) is None

    # Трек без прямой ссылки бесполезен: даже идеальное совпадение не годится.
    silent = [_hitmo_track("4", "Сплин", "Романс", url=None)]
    assert sources.pick_hitmo(silent, "Сплин", "Романс", 205) is None


def test_pick_hitmo_matches_whole_words():
    """«Романс» — это не «Романсы»: совпадение по целым словам, как в docstring."""
    other = [
        _hitmo_track(
            "9",
            "Сплин",
            "Романсы",
            url="https://ru.hitmoz.org/get/music/20200101/a.mp3",
            duration=205,
        )
    ]
    assert sources.pick_hitmo(other, "Сплин", "Романс", 205) is None

    same = [
        _hitmo_track(
            "1",
            "Сплин",
            "Романс",
            url="https://ru.hitmoz.org/get/music/20150101/b.mp3",
            duration=205,
            date=20150101,
        )
    ]
    # Пометки версии в запросе не мешают: «Live» — уточнение, а не другое слово.
    picked = sources.pick_hitmo(same, "Сплин", "Романс (Live)", 205)
    assert picked is not None
    assert picked.id == "1"


def test_pick_hitmo_skips_wrong_duration():
    """Длительность расходится больше чем на минуту — это другая версия/трек."""
    tracks = [
        _hitmo_track(
            "2",
            "Сплин",
            "Романс",
            url="https://ru.hitmoz.org/get/music/20100101/a.mp3",
            duration=400,
            date=20100101,
        ),
        _hitmo_track(
            "3",
            "Сплин",
            "Романс",
            url="https://ru.hitmoz.org/get/music/20200101/b.mp3",
            duration=210,
            date=20200101,
        ),
    ]
    picked = sources.pick_hitmo(tracks, "Сплин", "Романс", 205)
    assert picked is not None
    assert picked.id == "3"


def test_pick_hitmo_prefers_exact_duration_and_original_over_old_live():
    """Oliver Tree — Life Goes On: старый [UnreleasedLive] на 203 с не должен
    перебивать оригинал на 162 с при длительности трека в каталоге 161 с."""
    tracks = [
        _hitmo_track(
            "live",
            "Oliver Tree",
            "Life Goes On [UnreleasedLive]",
            url="https://ru.hitmox.net/get/music/20201210/Oliver_Tree_-_Life_Goes_On_UnreleasedLive_71913448.mp3",
            duration=203,
            date=20201210,
        ),
        _hitmo_track(
            "original",
            "Oliver Tree",
            "Life Goes On",
            url="https://ru.hitmoz.org/get/music/20210530/Oliver_Tree_-_Life_Goes_On_72985817.mp3",
            duration=162,
            date=20210530,
        ),
        _hitmo_track(
            "remix",
            "Oliver Tree",
            "Life Goes On (Alok Remix)",
            url="https://ru.hitmoz.org/get/music/20260506/remix.mp3",
            duration=161,
            date=20260506,
        ),
    ]
    picked = sources.pick_hitmo(tracks, "Oliver Tree", "Life Goes On", 161)
    assert picked is not None
    assert picked.id == "original"


def test_pick_hitmo_prefers_older_upload():
    """При равном праве выигрывает старая загрузка: поздние перезаливы пережаты."""
    tracks = [
        _hitmo_track(
            "new",
            "Сплин",
            "Романс",
            url="https://ru.hitmoz.org/get/music/20250101/x.mp3",
            duration=205,
            date=20250101,
        ),
        _hitmo_track(
            "old",
            "Сплин",
            "Романс",
            url="https://ru.hitmoz.org/get/music/20100101/y.mp3",
            duration=205,
            date=20100101,
        ),
    ]
    picked = sources.pick_hitmo(tracks, "Сплин", "Романс", 205)
    assert picked is not None
    assert picked.id == "old"


def test_pick_hitmo_rejects_cover_by_other_artist():
    """Чужой исполнитель — отказ, даже если он упомянут в названии кавера."""
    cover = _hitmo_track(
        "9",
        "Кавер-бэнд",
        "Романс (Сплин cover)",
        url="https://ru.hitmoz.org/get/music/20200101/a.mp3",
        duration=205,
    )
    assert sources.pick_hitmo([cover], "Сплин", "Романс", 205) is None

    right = _hitmo_track(
        "1",
        "Сплин",
        "Романс",
        url="https://ru.hitmoz.org/get/music/20150101/b.mp3",
        duration=205,
        date=20150101,
    )
    picked = sources.pick_hitmo([right], "Сплин", "Романс", 205)
    assert picked is not None
    assert picked.id == "1"

    # Исполнитель неизвестен, но название и длительность совпали точно —
    # такой кандидат годится: на HitMo оригинал часто залит без исполнителя.
    unknown = _hitmo_track(
        "2",
        "Неизвестный",
        "Романс",
        url="https://ru.hitmoz.org/get/music/20160101/c.mp3",
        duration=205,
    )
    picked = sources.pick_hitmo([unknown], "Сплин", "Романс", 205)
    assert picked is not None
    assert picked.id == "2"

    # Если название или длительность не точные, «Неизвестный» не угадывается.
    wrong_duration = _hitmo_track(
        "3",
        "Неизвестный",
        "Романс",
        url="https://ru.hitmoz.org/get/music/20160101/d.mp3",
        duration=210,
    )
    assert sources.pick_hitmo([wrong_duration], "Сплин", "Романс", 205) is None
    wrong_title = _hitmo_track(
        "4",
        "Неизвестный",
        "Романс (Live)",
        url="https://ru.hitmoz.org/get/music/20160101/e.mp3",
        duration=205,
    )
    assert sources.pick_hitmo([wrong_title], "Сплин", "Романс", 205) is None


def test_pick_hitmo_rejects_long_title_extra_and_prefers_unknown_exact():
    """GONE.Fludd — МАМБЛ: мешап с длинным названием не перебивает оригинал.

    В выдаче HitMo три загрузки «Неизвестный — МАМБЛ» (156 с) и мешап
    «GONE. Fludd и Украинськ весні (МЕШАП) — Червона калина листячко зелене
    и МАМБЛ» (138 с). Он совпадает и по артисту, и по слову «МАМБЛ», но это
    другой трек: длинное название-довесок отсеивается, а точные название и
    длительность разрешают кандидата с неизвестным исполнителем.
    """
    tracks = [
        _hitmo_track(
            "55408736",
            "Неизвестный",
            "МАМБЛ",
            url="https://ru.hitmoz.org/get/music/20180420/Neizvestnyjj_-_MAMBL_55408736.mp3",
            duration=156,
            date=20180420,
        ),
        _hitmo_track(
            "56312516",
            "Неизвестный",
            "МАМБЛ",
            url="https://ru.hitmoz.org/get/music/20180529/Neizvestnyjj_-_MAMBL_56312516.mp3",
            duration=156,
            date=20180529,
        ),
        _hitmo_track(
            "80803045",
            "Неизвестный",
            "МАМБЛ",
            url="https://ru.hitmoz.org/get/music/20260207/Neizvestnyjj_-_MAMBL_80803045.mp3",
            duration=156,
            date=20260207,
        ),
        _hitmo_track(
            "73921812",
            "GONE. Fludd и Украинськ весні (МЕШАП)",
            "Червона калина листячко зелене и МАМБЛ",
            url="https://ru.hitmoz.org/get/music/20220312/GONE_Fludd_i_Ukransk_vesln_MESHAP_-_CHervona_kalina_listyachko_zelene_i_MAMBL_73921812.mp3",
            duration=138,
            date=20220312,
        ),
    ]
    picked = sources.pick_hitmo(tracks, "GONE.Fludd", "МАМБЛ", 156)
    assert picked is not None
    assert picked.id == "55408736"

    # Один только мешап — не совпадение, даже если артист в нём тот же.
    assert sources.pick_hitmo(tracks[3:], "GONE.Fludd", "МАМБЛ", 156) is None

    # Настоящий артист при прочих равных важнее загрузки с «Неизвестным».
    known = _hitmo_track(
        "known",
        "GONE.Fludd",
        "МАМБЛ",
        url="https://ru.hitmoz.org/get/music/20200101/known.mp3",
        duration=157,
        date=20200101,
    )
    picked = sources.pick_hitmo([tracks[0], known], "GONE.Fludd", "МАМБЛ", 156)
    assert picked is not None
    assert picked.id == "known"


# --- 5. вывод `yt-dlp -g` -----------------------------------------------------


def test_parse_ytdlp_url():
    """`-g` печатает адрес, но рядом бывают предупреждения и манифест."""
    output = (
        "WARNING: [youtube] перекрытие ключей\n"
        "\n"
        "https://rr4---sn-abc.googlevideo.com/videoplayback?expire=1795000000&itag=140\n"
        "https://manifest.googlevideo.com/api/manifest/hls_playlist/expire/1795000000\n"
    )
    assert (
        sources.parse_ytdlp_url(output)
        == "https://rr4---sn-abc.googlevideo.com/videoplayback?expire=1795000000&itag=140"
    )

    assert sources.parse_ytdlp_url("") is None
    assert sources.parse_ytdlp_url("ERROR: Video unavailable") is None
    # Не-https адрес проксировать нельзя, значит и брать его незачем.
    assert sources.parse_ytdlp_url("http://rr4---sn-abc.googlevideo.com/x") is None


# --- 6. кэш живой ссылки ------------------------------------------------------

HITMO_URL = "https://ru.hitmoz.org/get/music/20250812/splin_-_romans.mp3"
YOUTUBE_URL = "https://rr4---sn-abc.googlevideo.com/videoplayback?expire=4102444800&itag=140"


def _no_search(*args, **kwargs):
    raise AssertionError("поиск не должен запускаться: ссылка уже в кэше")


def _insert_stream(path, url=HITMO_URL, expires_at="2026-11-21 18:00:00", provider="hitmo"):
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO source_streams(track_id, provider, url, mime, expires_at, last_ok_at) "
            "VALUES('tr_1', ?, ?, 'audio/mpeg', ?, '2026-11-21 12:00:00')",
            (provider, url, expires_at),
        )


def test_resolve_uses_cached_url(db, monkeypatch):
    """Живая ссылка отдаётся из `source_streams` без единого запроса к источнику."""
    _insert_stream(db)
    monkeypatch.setattr(sources, "_resolve_hitmo", _no_search)
    monkeypatch.setattr(sources, "_resolve_youtube", _no_search)

    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    stream = sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now)

    assert stream.provider == sources.PROVIDER_HITMO
    assert stream.url == HITMO_URL
    assert stream.mime == "audio/mpeg"
    assert stream.expires_at == "2026-11-21 18:00:00"


def test_expired_cached_url_is_not_used(db, monkeypatch):
    """Протухшая ссылка — не кэш: её нельзя отдавать клиенту, он получит 403."""
    _insert_stream(db, expires_at="2026-11-21 11:00:00")
    monkeypatch.setattr(sources, "_resolve_hitmo", lambda *a, **k: None)
    monkeypatch.setattr(sources, "_resolve_youtube", lambda *a, **k: None)

    with pytest.raises(sources.SourceError):
        sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=dt.datetime(2026, 11, 21, 12, 0, 0))


# --- 7. сохранение найденной ссылки -------------------------------------------


def test_resolve_saves_url(db, monkeypatch):
    """Найденная ссылка ложится в `source_streams` вместе со сроком годности."""
    seen: list[dict] = []

    def hitmo(artist, title, duration, *, mirrors):
        seen.append({"artist": artist, "title": title, "mirrors": mirrors})
        return sources.Candidate(
            provider=sources.PROVIDER_HITMO, url=HITMO_URL, mime="audio/mpeg", bitrate=320
        )

    def no_youtube(*args, **kwargs):
        raise AssertionError("первый источник дал ссылку — второй не нужен")

    monkeypatch.setattr(sources, "_resolve_hitmo", hitmo)
    monkeypatch.setattr(sources, "_resolve_youtube", no_youtube)

    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    stream = sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now)

    assert stream.url == HITMO_URL
    assert stream.expires_at == "2026-11-21 18:00:00"
    assert seen and seen[0]["title"] == "Романс"

    with connect(db) as conn:
        rows = conn.execute(
            "SELECT track_id, provider, url, mime, bitrate, expires_at, last_ok_at, last_error "
            "FROM source_streams"
        ).fetchall()

    assert [dict(row) for row in rows] == [
        {
            "track_id": "tr_1",
            "provider": "hitmo",
            "url": HITMO_URL,
            "mime": "audio/mpeg",
            "bitrate": 320,
            "expires_at": "2026-11-21 18:00:00",
            "last_ok_at": "2026-11-21 12:00:00",
            "last_error": None,
        }
    ]


def test_resolve_overwrites_expired_row(db, monkeypatch):
    """Протухшая строка перезаписывается целиком: новый адрес и новый срок.

    Если при перезаписи оставить старый `expires_at`, трек будет считаться
    протухшим сразу после поиска и переразрешаться на каждом клике.
    """
    old = "https://ru.hitmoz.org/get/music/20100101/old.mp3"
    _insert_stream(db, url=old, expires_at="2026-11-21 11:00:00")

    monkeypatch.setattr(
        sources,
        "_resolve_hitmo",
        lambda *a, **k: sources.Candidate(
            provider=sources.PROVIDER_HITMO, url=HITMO_URL, mime="audio/mpeg", bitrate=320
        ),
    )
    monkeypatch.setattr(sources, "_resolve_youtube", lambda *a, **k: None)

    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    stream = sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now)
    assert stream.url == HITMO_URL

    with connect(db) as conn:
        rows = conn.execute(
            "SELECT url, mime, bitrate, expires_at, last_ok_at FROM source_streams"
        ).fetchall()

    assert [dict(row) for row in rows] == [
        {
            "url": HITMO_URL,
            "mime": "audio/mpeg",
            "bitrate": 320,
            "expires_at": "2026-11-21 18:00:00",
            "last_ok_at": "2026-11-21 12:00:00",
        }
    ]

    # И сразу после этого трек играет из кэша, без нового поиска.
    monkeypatch.setattr(sources, "_resolve_hitmo", _no_search)
    again = sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now + dt.timedelta(minutes=1))
    assert again.url == HITMO_URL


def test_provider_error_falls_through_to_next(db, monkeypatch):
    """Упавший источник не срывает прослушивание: пробуем следующий."""
    def broken(*args, **kwargs):
        raise RuntimeError("капча")

    monkeypatch.setattr(sources, "_resolve_hitmo", broken)
    monkeypatch.setattr(
        sources,
        "_resolve_youtube",
        lambda *a, **k: sources.Candidate(provider=sources.PROVIDER_YOUTUBE, url=YOUTUBE_URL, mime="audio/mp4"),
    )

    stream = sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=dt.datetime(2026, 11, 21, 12, 0, 0))
    assert stream.provider == sources.PROVIDER_YOUTUBE
    assert stream.url == YOUTUBE_URL


# --- 8. кэш неудачи -----------------------------------------------------------


def test_failure_is_cached(db, monkeypatch):
    """Неудача помнится 5 минут: двадцатисекундный поиск не повторяем на каждый клик."""
    calls: list[str] = []

    def miss(provider):
        def inner(*args, **kwargs):
            calls.append(provider)
            return None

        return inner

    monkeypatch.setattr(sources, "_resolve_hitmo", miss("hitmo"))
    monkeypatch.setattr(sources, "_resolve_youtube", miss("youtube"))

    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    with pytest.raises(sources.SourceError):
        sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now)
    assert calls == ["hitmo", "youtube"]

    # Через 4 минуты — всё ещё «недавно не получилось», источник не трогаем.
    with pytest.raises(sources.SourceError):
        sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now + dt.timedelta(minutes=4))
    assert calls == ["hitmo", "youtube"]

    # Кэш истёк — право на новую попытку есть.
    with pytest.raises(sources.SourceError):
        sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now + dt.timedelta(minutes=6))
    assert calls == ["hitmo", "youtube", "hitmo", "youtube"]

    # Выдохшиеся записи не копятся: в памяти только живые неудачи.
    monkeypatch.setattr(sources, "_FAILURES", {"tr_old": now - dt.timedelta(minutes=10)})
    with pytest.raises(sources.SourceError):
        sources.resolve(db, "tr_2", "Сплин", "Выхода нет", 200, now=now)
    assert set(sources._FAILURES) == {"tr_2"}


# --- 9. ограничения параллельных поисков --------------------------------------


def test_hitmo_and_youtube_each_capped_at_two(db, monkeypatch):
    """Два параллельных поиска HitMo и независимо до двух процессов YouTube."""
    hitmo_running = 0
    hitmo_peak = 0
    yt_running = 0
    yt_peak = 0
    guard = threading.Lock()

    def slow_hitmo(*args, **kwargs):
        nonlocal hitmo_running, hitmo_peak
        with guard:
            hitmo_running += 1
            hitmo_peak = max(hitmo_peak, hitmo_running)
        time.sleep(0.1)
        with guard:
            hitmo_running -= 1
        return None

    def slow_youtube(*args, **kwargs):
        nonlocal yt_running, yt_peak
        with guard:
            yt_running += 1
            yt_peak = max(yt_peak, yt_running)
        time.sleep(0.15)
        with guard:
            yt_running -= 1
        return None

    monkeypatch.setattr(sources, "_resolve_hitmo", slow_hitmo)
    monkeypatch.setattr(sources, "_resolve_youtube", slow_youtube)

    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    start = threading.Barrier(3)

    def worker(track_id: str, title: str) -> None:
        start.wait()
        with pytest.raises(sources.SourceError):
            sources.resolve(db, track_id, "Сплин", title, 200, now=now)

    threads = [
        threading.Thread(target=worker, args=("tr_1", "Романс")),
        threading.Thread(target=worker, args=("tr_2", "Выхода нет")),
        threading.Thread(target=worker, args=("tr_3", "Линия жизни")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert hitmo_peak == 2
    assert yt_peak <= 2


def test_failure_cache_is_thread_safe_under_load(db):
    """Кэш неудач трогают разные потоки: без лока итерация рвётся.

    `_remember_failure` перебирает `_FAILURES.items()`, а соседний поток в это
    время делает `pop`. Гонка тут редкая: чтобы она ловилась не «3 раза из 5»,
    переключение потоков ускорено до предела — тогда мутация (снять лок) падает
    каждый прогон, а не по настроению планировщика.
    """
    base = dt.datetime(2026, 11, 21, 12, 0, 0)
    errors: list[Exception] = []

    def worker(index: int) -> None:
        try:
            for step in range(400):
                moment = base + dt.timedelta(seconds=step)
                sources._remember_failure(f"tr_{index}_{step}", moment)
                sources._recently_failed(f"tr_{index}_{step}", moment)
        except Exception as exc:  # noqa: BLE001 — тест ровно про «тут тихо»
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    previous = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
    finally:
        sys.setswitchinterval(previous)

    assert errors == []
    # TTL 300 с: выдохшиеся записи вычищаются, словарь не растёт по шагам.
    assert 0 < len(sources._FAILURES) <= 8 * 300


# --- 10. адрес вне allowlist ---------------------------------------------------


def test_rejects_foreign_url(db, monkeypatch):
    """Что бы источник ни вернул, чужой адрес не попадает ни в базу, ни в прокси."""
    monkeypatch.setattr(
        sources,
        "_resolve_hitmo",
        lambda *a, **k: sources.Candidate(provider=sources.PROVIDER_HITMO, url="https://evil.example/x.mp3"),
    )
    monkeypatch.setattr(sources, "_resolve_youtube", lambda *a, **k: None)

    now = dt.datetime(2026, 11, 21, 12, 0, 0)
    with pytest.raises(sources.SourceError):
        sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now)

    with connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM source_streams").fetchone()["n"] == 0

    # Отказ не отменяет трек навсегда: после TTL честный адрес принимается.
    monkeypatch.setattr(
        sources,
        "_resolve_hitmo",
        lambda *a, **k: sources.Candidate(provider=sources.PROVIDER_HITMO, url=HITMO_URL),
    )
    stream = sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=now + dt.timedelta(minutes=6))
    assert stream.url == HITMO_URL


# --- реальные добытчики: команда `yt-dlp`, разбор вывода, вызов HitMo ---------


class _Done:
    """Ответ подпроцесса, как его увидит `_resolve_youtube`."""

    def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_ytdlp_command_gets_url_only():
    """`-g` — это «дай адрес», а не «скачай»: файла на диске быть не должно."""
    command = sources.ytdlp_command("Сплин Романс")

    assert command[1:3] == ["-m", "yt_dlp"]
    assert "-g" in command
    assert "bestaudio[ext=m4a]/bestaudio" in command
    assert "--no-playlist" in command
    assert command[-1] == "ytsearch1:Сплин Романс"

    # Никакой записи на диск: ни выходного шаблона, ни постобработки.
    assert "-o" not in command
    assert "--extract-audio" not in command


def test_youtube_resolver_uses_subprocess_output(monkeypatch):
    """Адрес берётся из stdout подпроцесса; сбой, таймаут и мусор — это None."""
    calls: dict = {}

    def fake_run(command, timeout):
        calls["command"] = command
        calls["timeout"] = timeout
        return _Done(0, stdout=YOUTUBE_URL + "\n")

    monkeypatch.setattr(sources, "_run", fake_run)
    found = sources._resolve_youtube("Rammstein", "Sonne", 200, timeout=12.5)

    assert found == sources.Candidate(
        provider=sources.PROVIDER_YOUTUBE, url=YOUTUBE_URL, mime="audio/mp4"
    )
    assert calls["timeout"] == 12.5
    assert calls["command"][-1] == "ytsearch1:Rammstein Sonne"

    monkeypatch.setattr(sources, "_run", lambda *a, **k: _Done(1, stderr="ERROR: Video unavailable"))
    assert sources._resolve_youtube("Rammstein", "Sonne", 200, timeout=1) is None

    def timeout(*args, **kwargs):
        raise TimeoutExpired(cmd="yt-dlp", timeout=1)

    monkeypatch.setattr(sources, "_run", timeout)
    assert sources._resolve_youtube("Rammstein", "Sonne", 200, timeout=1) is None


def test_hitmo_resolver_maps_search_result(monkeypatch):
    """HitMo отдаёт mp3: провайдер, mime и битрейт выставляются здесь, не в воркере."""
    from app import hitmo as hitmo_module

    track = _hitmo_track(
        "1", "Сплин", "Романс", url=HITMO_URL, duration=205, date=20150101, bitrate=320
    )
    monkeypatch.setattr(hitmo_module, "search", lambda artist, title, **kwargs: [track])

    found = sources._resolve_hitmo("Сплин", "Романс", 205, mirrors=("https://ru.hitmoz.org",))
    assert found == sources.Candidate(
        provider=sources.PROVIDER_HITMO, url=HITMO_URL, mime="audio/mpeg", bitrate=320
    )

    def broken(*args, **kwargs):
        raise RuntimeError("капча")

    monkeypatch.setattr(hitmo_module, "search", broken)
    assert sources._resolve_hitmo("Сплин", "Романс", 205, mirrors=()) is None


def test_provider_error_does_not_log_secret_url(db, monkeypatch, caplog):
    """В лог не попадает адрес источника: в нём подпись и срок, это не наше дело.

    HTTP-клиенты валят в текст исключения полный URL, а подпись googlevideo —
    ровно тот секрет, который нельзя светить в журнале сервиса.
    """
    leaked = "https://rr1---sn-abc.googlevideo.com/videoplayback?expire=1&sig=SECRET"

    def broken(*args, **kwargs):
        raise RuntimeError(f"ssl error while fetching {leaked}")

    monkeypatch.setattr(sources, "_resolve_hitmo", broken)
    monkeypatch.setattr(sources, "_resolve_youtube", lambda *a, **k: None)

    with caplog.at_level("WARNING", logger="dmu.core.sources"):
        with pytest.raises(sources.SourceError):
            sources.resolve(db, "tr_1", "Сплин", "Романс", 205, now=dt.datetime(2026, 11, 21, 12, 0, 0))

    assert "SECRET" not in caplog.text


def test_hitmo_error_does_not_log_secret_url(monkeypatch, caplog):
    """Ошибку HitMo ловит сам добытчик источника — и тоже не пересказывает URL."""
    from app import hitmo as hitmo_module

    leaked = "https://ru.hitmoz.org/get/music/20250812/x.mp3?sig=SECRET"

    def broken_search(*args, **kwargs):
        raise RuntimeError(f"timeout {leaked}")

    monkeypatch.setattr(hitmo_module, "search", broken_search)

    with caplog.at_level("WARNING", logger="dmu.core.sources"):
        assert sources._resolve_hitmo("Сплин", "Романс", 205, mirrors=()) is None

    assert "SECRET" not in caplog.text


# --- дефект 6: зависимость для `python -m yt_dlp` ------------------------------


def test_ytdlp_is_declared_dependency():
    """`python -m yt_dlp` на проде запускается из venv core: пакет должен быть в списке.

    Без него добытчик YouTube не стартует вообще, а тесты этого не заметят:
    подпроцесс в pytest подменён.
    """
    requirements = Path(__file__).resolve().parents[1] / "requirements.txt"
    lines = [
        line.split("#")[0].strip().lower()
        for line in requirements.read_text(encoding="utf-8").splitlines()
    ]
    assert any(line.startswith("yt-dlp") for line in lines), "yt-dlp нет в core/requirements.txt"
    # Точная версия, а не `>=`: новый релиз экстрактора не должен приезжать на
    # прод сам. Обновление — осознанно, через `core/scripts/smoke_sources.py`.
    assert any(line.startswith("yt-dlp==") for line in lines), "yt-dlp должен быть запинен точной версией"


def test_pending_warm_does_not_reserve_the_clicked_track(db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(sources, "_resolve_hitmo", lambda *a, **k: sources.Candidate("hitmo", HITMO_URL))
    with ThreadPoolExecutor(1) as pool:
        with sources._admission(True, False, None):
            waiting = pool.submit(
                sources.resolve, db, "tr_2", "A", "B", background=True, upcoming=True
            )
            with sources._WARM_EPOCH_LOCK:
                assert sources._WARM_EPOCH_LOCK.wait_for(lambda: sources._NEXT_WAITERS == 1, 1)
            assert "tr_2" not in sources._TRACK_LOCKS
            sources.abandon_warm()
            assert sources.resolve(db, "tr_2", "A", "B").url == HITMO_URL
            with pytest.raises(sources.SourceError, match="отменён"):
                waiting.result(timeout=1)
    assert not sources._TRACK_LOCKS


def test_same_track_wait_has_a_deadline(db, monkeypatch):
    monkeypatch.setattr(sources, "RESOLVE_WAIT_TIMEOUT", 0.01)
    with sources._track_lock("tr_1"):
        with pytest.raises(sources.SourceError, match="занят"):
            sources.resolve(db, "tr_1", "A", "B")
        assert sources._TRACK_LOCKS["tr_1"][1] == 1
    assert "tr_1" not in sources._TRACK_LOCKS
