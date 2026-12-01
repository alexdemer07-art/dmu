"""HitMo: разбор живой разметки и выбор версии. Сети здесь нет."""

from __future__ import annotations

from pathlib import Path

import pytest

from worker import hitmo, resolver

FIXTURES = Path(__file__).parent / "fixtures"


def read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def search_tracks() -> list[hitmo.HitmoTrack]:
    return hitmo.parse_search(read("hitmo_search.html"), "https://ru.hitmoz.org")


def track(
    title: str,
    artist: str = "Сплин",
    duration: int | None = 205,
    url: str | None = "https://ru.hitmoz.org/get/music/20101111/x_1.mp3",
    date: int | None = 20101111,
) -> hitmo.HitmoTrack:
    return hitmo.HitmoTrack(
        id="1", artist=artist, title=title, duration=duration, url=url, date=date
    )


# --- разбор выдачи ------------------------------------------------------------


def test_parse_search_reads_the_whole_result_list():
    tracks = search_tracks()
    assert len(tracks) == 8


def test_parse_search_reads_artist_title_and_duration():
    first = search_tracks()[0]
    assert first.artist == "Сплин"
    assert first.title == "Романс"
    assert first.duration == 205, "03:25 из track__fulltime"
    assert first.id == "79402154", "префикс track-id- отрезан"
    assert first.page_url == "https://ru.hitmoz.org/song/79402154"


def test_parse_search_prefers_320_link_over_the_cuts_one():
    """В data-musmeta часто лежит /get/cuts/… — это 128 кбит/с, а не 320."""
    second = search_tracks()[1]
    assert second.url == "https://ru.hitmoz.org/get/music/20250815/Splin_-_Romans_79447008.mp3"
    assert "/get/cuts/" not in second.url


def test_parse_search_takes_the_date_from_the_link():
    assert search_tracks()[0].date == 20250812


def test_parse_search_builds_links_on_the_requested_mirror():
    tracks = hitmo.parse_search(read("hitmo_search.html"), "https://ru.hitmox.net")
    assert all(item.url.startswith("https://ru.hitmox.net/get/music/") for item in tracks)


def test_parse_search_on_empty_page_gives_nothing():
    assert hitmo.parse_search(read("hitmo_search_empty.html")) == []


def test_parse_search_survives_broken_musmeta():
    """Сломанный JSON в атрибуте — не повод терять трек: есть же текст в блоках."""
    page = read("hitmo_search.html").replace(
        'data-musmeta=\'{"artist":"\\u0421\\u043f\\u043b\\u0438\\u043d"', "data-musmeta='{oops"
    )
    tracks = hitmo.parse_search(page)
    assert len(tracks) == 8
    assert tracks[0].artist == "Сплин", "взято из track__desc"
    assert tracks[0].title == "Романс", "взято из track__title"


def test_parse_search_without_download_link_has_no_url():
    page = (
        '<ul class="tracks__list">'
        '<li class="tracks__item track" data-musmeta=\'{"artist":"A","title":"B"}\'>'
        '<div class="track__title">B</div>'
        '<div class="track__desc">A</div>'
        "</li></ul>"
    )
    tracks = hitmo.parse_search(page)
    assert len(tracks) == 1
    assert tracks[0].url is None


# --- разбор карточки трека ----------------------------------------------------


def test_parse_song_reads_link_duration_and_bitrate():
    song = hitmo.parse_song(read("hitmo_song.html"), "https://ru.hitmoz.org")
    assert song is not None
    assert song.artist == "Сплин"
    assert song.title == "Романс"
    assert song.duration == 205
    assert song.bitrate == 320, "из подписи «MP3 320Kbps»"
    assert song.url == "https://ru.hitmoz.org/get/music/20250812/Splin_-_Romans_79402154.mp3"
    assert song.date == 20250812


def test_parse_song_works_without_musmeta():
    page = (
        '<h1 class="p-track-title">Сплин - Романс</h1>'
        '<div class="track__fulltime">03:25</div>'
        '<a href="//ru.hitmox.net/get/music/20101111/Splin_-_Romans_1.mp3"'
        ' class="p-track-download__btn">Скачать MP3</a>'
    )
    song = hitmo.parse_song(page, "https://ru.hitmox.net")
    assert song is not None
    assert (song.artist, song.title) == ("Сплин", "Романс")
    assert song.url == "https://ru.hitmox.net/get/music/20101111/Splin_-_Romans_1.mp3"
    assert song.duration == 205


def test_parse_song_without_any_link_gives_none():
    assert hitmo.parse_song("<h1 class=\"p-track-title\">Сплин - Романс</h1>") is None


def test_parse_song_picks_the_block_that_matches_the_page():
    """Перед основным треком могут попасть блоки рекомендаций."""
    recommendation = (
        '<div class="tracks__item track" data-musid="track-id-111"'
        ' data-musmeta=\'{"artist":"Другой","title":"Чужая","id":"track-id-111"}\'>'
        '<a href="/song/111" class="track__info-l">'
        '<div class="track__title">Чужая</div><div class="track__desc">Другой</div></a>'
        "</div>"
    )
    main = (
        '<div class="tracks__item track" data-musid="track-id-79402154"'
        ' data-musmeta=\'{"artist":"Сплин","title":"Романс","id":"track-id-79402154"}\'>'
        '<a href="/song/79402154" class="track__info-l">'
        '<div class="track__title">Романс</div><div class="track__desc">Сплин</div></a>'
        "</div>"
    )
    page = (
        '<h1 class="p-track-title">Сплин - Романс</h1>'
        + recommendation
        + main
        + '<a href="/get/music/20101111/x_1.mp3" class="p-track-download__btn">Скачать</a>'
    )
    song = hitmo.parse_song(page, page_href="https://ru.hitmoz.org/song/79402154")
    assert song is not None
    assert (song.artist, song.title) == ("Сплин", "Романс")


# --- мелочи разбора -----------------------------------------------------------


@pytest.mark.parametrize(
    "text,seconds",
    [("03:25", 205), ("3:25", 205), ("1:02:03", 3723), (" 00:07 ", 7), ("", None), ("abc", None)],
)
def test_parse_duration(text, seconds):
    assert hitmo.parse_duration(text) == seconds


@pytest.mark.parametrize(
    "url,date",
    [
        ("https://ru.hitmoz.org/get/music/20250812/Splin_-_Romans_1.mp3", 20250812),
        ("/get/music/20101111/x.mp3", 20101111),
        ("https://ru.hitmoz.org/get/cuts/aa/bb/hash/1/x.mp3", None),
        ("https://ru.hitmoz.org/get/music/20251340/x.mp3", None),
        (None, None),
    ],
)
def test_parse_date(url, date):
    assert hitmo.parse_date(url) == date


def test_parse_bitrate_reads_the_option_label():
    assert hitmo.parse_bitrate("MP3\xa0320Kbps, 7.95 Мб") == 320
    assert hitmo.parse_bitrate("MP3 64Kbps, 1.56 Мб") == 64
    assert hitmo.parse_bitrate("без битрейта") is None


@pytest.mark.parametrize(
    "url,expected",
    [
        ("/get/music/x.mp3", "https://h.org/get/music/x.mp3"),
        ("//ru.hitmox.net/get/music/x.mp3", "https://ru.hitmox.net/get/music/x.mp3"),
        ("https://cdn/x.mp3", "https://cdn/x.mp3"),
        ("", None),
        (None, None),
    ],
)
def test_absolute_url(url, expected):
    assert hitmo.absolute_url(url, "https://h.org") == expected


def test_queries_do_not_add_uncensored_marker():
    """Поиск HitMo буквальный: «без цензуры» в запросе обнуляет выдачу."""
    assert hitmo.build_queries("Сплин", "Романс") == ["Сплин Романс", "Романс"]
    assert hitmo.build_queries("", "Романс") == ["Романс"]
    assert hitmo.build_queries("", "") == []


def test_looks_blocked_spots_the_challenge_page():
    assert hitmo.looks_blocked("<title>Just a moment...</title>")
    assert not hitmo.looks_blocked('<li class="tracks__item">')


# --- выбор версии -------------------------------------------------------------


def test_pick_hitmo_best_prefers_the_oldest_copy():
    """Счёт у одинаковых загрузок равный — выигрывает самая ранняя по дате."""
    best = resolver.pick_hitmo_best(search_tracks(), "Сплин", "Романс", 205)
    assert best is not None
    assert best.source == resolver.SOURCE_HITMO
    assert best.date == 20111211


def test_pick_hitmo_best_requires_both_artist_and_title():
    assert resolver.pick_hitmo_best(search_tracks(), "Кино", "Романс", 205) is None
    assert resolver.pick_hitmo_best(search_tracks(), "Сплин", "Выхода нет", 205) is None


def test_pick_hitmo_best_rejects_karaoke_minus_and_instrumental():
    tracks = [
        track("Романс (минус)"),
        track("Романс (караоке)"),
        track("Романс (instrumental)"),
    ]
    assert resolver.pick_hitmo_best(tracks, "Сплин", "Романс", 205) is None


def test_pick_hitmo_best_rejects_wrong_duration():
    assert resolver.pick_hitmo_best([track("Романс", duration=600)], "Сплин", "Романс", 205) is None


def test_pick_hitmo_best_skips_tracks_without_link():
    assert resolver.pick_hitmo_best([track("Романс", url=None)], "Сплин", "Романс", 205) is None


def test_pick_hitmo_best_without_date_keeps_score_order():
    fresh = track("Романс", url="https://h/get/music/20250812/a_1.mp3", date=20250812)
    dated_old = track("Романс", url="https://h/get/music/20101111/a_2.mp3", date=20101111)
    undated = track("Романс", url="https://h/get/cuts/x/a_3.mp3", date=None)
    best = resolver.pick_hitmo_best([undated, fresh, dated_old], "Сплин", "Романс", 205)
    assert best is not None
    assert best.date == 20101111


def test_pick_hitmo_best_prefers_the_uncensored_copy():
    """Ради того и затевался HitMo: explicit-версия важнее свежести загрузки."""
    plain = track("Романс", url="https://h/get/music/20101111/a_1.mp3", date=20101111)
    marked = track("Романс (без цензуры)", url="https://h/get/music/20250101/a_2.mp3", date=20250101)
    best = resolver.pick_hitmo_best([plain, marked], "Сплин", "Романс", 205)
    assert best is not None
    assert best.date == 20250101


# --- сетевой слой без сети ----------------------------------------------------


class FakeResponse:
    def __init__(self, text: str, status: int = 200) -> None:
        self.text = text
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeClient:
    """httpx-клиент на минимуме: отдаёт заготовленные страницы по адресу.

    Ключи — префиксы адресов; длинный префикс важнее короткого, поэтому
    «…/song/1» перекрывает «https://ru.hitmoz.org».
    """

    def __init__(self, pages: dict[str, str | Exception]) -> None:
        self.pages = pages
        self.requested: list[str] = []

    def get(self, url: str, params: dict | None = None) -> FakeResponse:
        self.requested.append(url)
        for prefix in sorted(self.pages, key=len, reverse=True):
            if url.startswith(prefix):
                page = self.pages[prefix]
                if isinstance(page, Exception):
                    raise page
                return FakeResponse(page)
        raise RuntimeError(f"нет заготовки для {url}")


def test_search_goes_to_the_next_mirror_when_the_first_fails():
    client = FakeClient(
        {
            "https://dead.hitmoz.example": RuntimeError("нет соединения"),
            "https://ru.hitmox.net": read("hitmo_search.html"),
        }
    )
    tracks = hitmo.search(
        "Сплин",
        "Романс",
        mirrors=("https://dead.hitmoz.example", "https://ru.hitmox.net"),
        client=client,
    )
    assert len(tracks) == 8
    assert tracks[0].url.startswith("https://ru.hitmox.net/")


def test_search_skips_the_mirror_that_shows_a_captcha():
    client = FakeClient(
        {
            "https://ru.hitmoz.org": "<html><title>Just a moment...</title></html>",
            "https://ru.hitmox.net": read("hitmo_search.html"),
        }
    )
    tracks = hitmo.search("Сплин", "Романс", client=client)
    assert len(tracks) == 8


def test_search_gives_up_quietly_when_nobody_has_the_track():
    client = FakeClient({"https://ru.hitmoz.org": read("hitmo_search_empty.html")})
    assert hitmo.search("Сплин", "Романс", mirrors=("https://ru.hitmoz.org",), client=client) == []


def test_search_asks_artist_then_title_alone():
    client = FakeClient({"https://ru.hitmoz.org": read("hitmo_search_empty.html")})
    hitmo.search("Сплин", "Романс", mirrors=("https://ru.hitmoz.org",), client=client)
    assert len(client.requested) == 2, "второй запрос — только название"
    assert client.requested[1].endswith("q=%D0%A0%D0%BE%D0%BC%D0%B0%D0%BD%D1%81")


def test_search_moves_to_the_next_mirror_when_queries_are_empty():
    client = FakeClient(
        {
            "https://ru.hitmoz.org": read("hitmo_search_empty.html"),
            "https://ru.hitmox.net": read("hitmo_search.html"),
        }
    )
    tracks = hitmo.search(
        "Сплин", "Романс", mirrors=("https://ru.hitmoz.org", "https://ru.hitmox.net"), client=client
    )
    assert len(tracks) == 8


def test_search_does_not_wait_for_a_hanging_mirror():
    """Живое зеркало отвечает сразу, а зависшее не должно держать поиск.

    Раньше зеркала опрашивались по очереди: «The Weeknd — Blinding Lights»
    висел 20 с на первом, пока второе было готово ответить.
    """
    import time

    class SlowClient(FakeClient):
        def get(self, url: str, params: dict | None = None) -> FakeResponse:
            if url.startswith("https://slow.hitmoz.example"):
                time.sleep(0.6)
                raise RuntimeError("таймаут")
            return super().get(url, params)

    client = SlowClient({"https://ru.hitmox.net": read("hitmo_search.html")})
    started = time.monotonic()
    tracks = hitmo.search(
        "Сплин",
        "Романс",
        mirrors=("https://slow.hitmoz.example", "https://ru.hitmox.net"),
        client=client,
    )

    assert len(tracks) == 8
    assert time.monotonic() - started < 0.5, "поиск ждал зависшее зеркало"


def test_search_takes_the_faster_mirror():
    """Выигрывает тот, кто ответил раньше: порядок в списке — не догма."""
    import time

    class SlowClient(FakeClient):
        def get(self, url: str, params: dict | None = None) -> FakeResponse:
            if url.startswith("https://ru.hitmoz.org"):
                time.sleep(0.3)
            return super().get(url, params)

    client = SlowClient(
        {
            "https://ru.hitmoz.org": read("hitmo_search.html"),
            "https://ru.hitmox.net": read("hitmo_search.html"),
        }
    )
    tracks = hitmo.search(
        "Сплин", "Романс", mirrors=("https://ru.hitmoz.org", "https://ru.hitmox.net"), client=client
    )
    assert tracks[0].url.startswith("https://ru.hitmox.net/")


def test_search_fills_the_missing_link_from_the_song_page():
    """Если сайт спрятал ссылку из выдачи, карточка трека её отдаёт."""
    listing = (
        '<ul class="tracks__list">'
        '<li class="tracks__item track"'
        ' data-musmeta=\'{"artist":"Сплин","title":"Романс","id":"track-id-79402154"}\'>'
        '<a href="/song/79402154" class="track__info-l">'
        '<div class="track__title">Романс</div>'
        '<div class="track__desc">Сплин</div>'
        "</a></li></ul>"
    )
    client = FakeClient(
        {
            "https://ru.hitmoz.org": read("hitmo_search_empty.html"),
            "https://ru.hitmoz.org/search": listing,
            "https://ru.hitmoz.org/song/79402154": read("hitmo_song.html"),
        }
    )
    tracks = hitmo.search("Сплин", "Романс", mirrors=("https://ru.hitmoz.org",), client=client)
    assert len(tracks) == 1
    assert tracks[0].url == "https://ru.hitmoz.org/get/music/20250812/Splin_-_Romans_79402154.mp3"
    assert tracks[0].duration == 205
    assert tracks[0].bitrate == 320


def test_fetch_song_reads_the_track_page():
    client = FakeClient({"https://ru.hitmoz.org/song/79402154": read("hitmo_song.html")})
    song = hitmo.fetch_song("https://ru.hitmoz.org/song/79402154", client=client)
    assert song is not None
    assert song.duration == 205
    assert song.url.endswith("Splin_-_Romans_79402154.mp3")
