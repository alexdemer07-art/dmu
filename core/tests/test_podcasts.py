"""Каталог подкастов: маппинг Apple, кэш, полки и ошибки без сети."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app import podcasts
from app.db import connect, init_db

FIXTURES = Path(__file__).parent / "fixtures" / "podcasts"

SEARCH_RAW = {
    "collectionId": 111,
    "collectionName": "Подкаст про тест",
    "artistName": "Автор",
    "feedUrl": "https://example.test/rss.xml",
    "artworkUrl600": "https://img.example.test/600.jpg",
    "genres": ["История", "Подкасты"],
    "primaryGenreName": "История",
    "country": "RUS",
}

CHART_RAW = {
    "id": "222",
    "name": "Топ шоу",
    "artistName": "Автор 2",
    "artworkUrl100": "https://img.example.test/100.jpg",
    "genres": [{"genreId": "1487", "name": "История"}],
    "url": "https://podcasts.apple.com/ru/podcast/id222",
}

LOOKUP_RAW = {
    "collectionId": 222,
    "collectionName": "Топ шоу",
    "artistName": "Автор 2",
    "feedUrl": "https://example.test/top.xml",
    "artworkUrl600": "https://img.example.test/top600.jpg",
    "genres": ["История", "Подкасты"],
}


def test_apple_show_item_normalizes_search_chart_and_lookup():
    search = podcasts.apple_show_item(SEARCH_RAW)
    assert search["id"] == "pd_111"
    assert search["apple_id"] == "111"
    assert search["title"] == "Подкаст про тест"
    assert search["author"] == "Автор"
    assert search["feed_url"] == "https://example.test/rss.xml"
    assert search["cover_url"].endswith("600.jpg")
    assert search["genres"] == ["История", "Подкасты"]

    chart = podcasts.apple_show_item(CHART_RAW)
    assert chart["id"] == "pd_222"
    assert chart["title"] == "Топ шоу"
    assert chart["feed_url"] is None
    assert chart["genres"] == ["История"]

    assert podcasts.apple_show_item({"name": "без id"}) is None
    assert podcasts.apple_show_item({"id": "1", "name": ""}) is None


def test_upsert_shows_keeps_feed_fields_and_updates_metadata(tmp_path):
    db = tmp_path / "dmu.db"
    init_db(db)
    with connect(db) as conn:
        podcasts.upsert_shows(conn, [podcasts.apple_show_item(SEARCH_RAW)])
        conn.execute(
            "UPDATE podcast_shows SET feed_fetched_at = '2026-12-22T00:00:00Z', "
            "description = 'Описание', rejected_lang = 0 WHERE id = 'pd_111'"
        )
        podcasts.upsert_shows(conn, [{**podcasts.apple_show_item(SEARCH_RAW), "feed_url": None, "title": "Новое имя"}])
    with connect(db) as conn:
        row = conn.execute("SELECT * FROM podcast_shows WHERE id = 'pd_111'").fetchone()
    assert row["title"] == "Новое имя"
    assert row["feed_url"] == "https://example.test/rss.xml"
    assert row["feed_fetched_at"] == "2026-12-22T00:00:00Z"
    assert row["description"] == "Описание"


def test_persist_apple_items_canonicalizes_duplicate_feed_url(tmp_path):
    """Один feedUrl под разными collectionId не должен ронять сохранение."""
    db = tmp_path / "dmu.db"
    init_db(db)
    first = {**SEARCH_RAW, "collectionId": 501}
    duplicate = {**SEARCH_RAW, "collectionId": 502, "collectionName": "Переиздание"}
    other = {**SEARCH_RAW, "collectionId": 503, "feedUrl": "https://example.test/other.xml"}

    # Внутри одного батча дубль схлопывается в первое шоу.
    shows = podcasts._persist_apple_items(db, [first, duplicate, other])
    assert [show["id"] for show in shows] == ["pd_501", "pd_503"]

    # Между батчами дубль ведётся на уже сохранённый id.
    again = podcasts._persist_apple_items(db, [duplicate])
    assert [show["id"] for show in again] == ["pd_501"]

    with connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM podcast_shows").fetchone()[0] == 2
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM podcast_shows WHERE id = 'pd_502'"
            ).fetchone()[0]
            == 0
        )


def _fake_fetch_factory(calls: list):
    async def fake_fetch(url: str, params: dict | None = None) -> dict:
        calls.append((url, params))
        if "marketingtools" in url:
            return {"feed": {"results": [CHART_RAW]}}
        term = (params or {}).get("term", "")
        if term == "тестовый подкаст":
            return {"results": [SEARCH_RAW]}
        for key, title, queries, genre_ids, words in podcasts.GENRE_SHELVES:
            if term in queries:
                raw = {
                    **SEARCH_RAW,
                    "collectionId": 300 + len(key),
                    "collectionName": f"Шоу {title}",
                    "genres": [title, "Подкасты"],
                    "primaryGenreName": title,
                    "feedUrl": f"https://example.test/{key}.xml",
                }
                return {"results": [raw]}
        return {"results": []}

    return fake_fetch


@pytest.mark.anyio
async def test_search_directory_maps_persists_and_caches(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    monkeypatch.setattr(podcasts, "APPLE_MIN_INTERVAL_SECONDS", 0)
    calls: list = []
    monkeypatch.setattr(podcasts, "_fetch_json", _fake_fetch_factory(calls))

    result = await podcasts.search_directory(db, "  тестовый подкаст ", 10)
    assert result["status"] == "ok"
    assert result["query"] == "тестовый подкаст"
    assert result["shows"][0]["id"] == "pd_111"
    assert result["shows"][0]["cover_url"].endswith("600.jpg")
    assert len(calls) == 1
    assert calls[0][1]["country"] == "ru"
    assert calls[0][1]["lang"] == "ru"
    assert calls[0][1]["media"] == "podcast"

    # Второй тот же запрос — из кэша, без сети.
    again = await podcasts.search_directory(db, "тестовый подкаст", 10)
    assert again["shows"][0]["id"] == "pd_111"
    assert len(calls) == 1

    with connect(db) as conn:
        row = conn.execute("SELECT * FROM podcast_shows WHERE id = 'pd_111'").fetchone()
    assert row["feed_url"] == "https://example.test/rss.xml"
    assert row["apple_id"] == "111"


@pytest.mark.anyio
async def test_search_uses_stale_cache_when_apple_fails(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    monkeypatch.setattr(podcasts, "APPLE_MIN_INTERVAL_SECONDS", 0)
    calls: list = []
    monkeypatch.setattr(podcasts, "_fetch_json", _fake_fetch_factory(calls))
    await podcasts.search_directory(db, "тестовый подкаст", 10)

    # Протухаем кэш и роняем сеть: ответ должен остаться из старого кэша.
    with connect(db) as conn:
        conn.execute(
            "UPDATE catalog_cache SET fetched_at = datetime('now', '-2 days') "
            "WHERE key LIKE 'podcasts:search%'"
        )

    async def boom(url: str, params: dict | None = None):
        raise podcasts.PodcastError("Apple unavailable: HTTP 503")

    monkeypatch.setattr(podcasts, "_fetch_json", boom)
    result = await podcasts.search_directory(db, "тестовый подкаст", 10)
    assert result["shows"][0]["id"] == "pd_111"


@pytest.mark.anyio
async def test_search_fails_honestly_without_cache(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    monkeypatch.setattr(podcasts, "APPLE_MIN_INTERVAL_SECONDS", 0)

    async def boom(url: str, params: dict | None = None):
        raise podcasts.PodcastError("Apple unavailable: HTTP 429")

    monkeypatch.setattr(podcasts, "_fetch_json", boom)
    with pytest.raises(podcasts.PodcastError):
        await podcasts.search_directory(db, "нет кэша", 10)
    with pytest.raises(podcasts.PodcastError):
        await podcasts.search_directory(db, "   ", 10)


@pytest.mark.anyio
async def test_home_shelves_builds_top_and_genres_and_caches(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    monkeypatch.setattr(podcasts, "APPLE_MIN_INTERVAL_SECONDS", 0)
    calls: list = []
    monkeypatch.setattr(podcasts, "_fetch_json", _fake_fetch_factory(calls))

    result = await podcasts.home_shelves(db)
    assert result["status"] == "ok"
    keys = [shelf["key"] for shelf in result["shelves"]]
    assert keys[0] == "top_ru"
    assert keys == ["top_ru", *[f"genre:{item[0]}" for item in podcasts.GENRE_SHELVES]]
    assert result["shelves"][0]["shows"][0]["id"] == "pd_222"
    expected_calls = 1 + sum(len(item[2]) for item in podcasts.GENRE_SHELVES)
    assert len(calls) == expected_calls

    # Второй заход — только кэш.
    again = await podcasts.home_shelves(db)
    assert len(again["shelves"]) == len(result["shelves"])
    assert len(calls) == expected_calls


@pytest.mark.anyio
async def test_genre_shelf_falls_back_when_genre_names_do_not_match(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    monkeypatch.setattr(podcasts, "APPLE_MIN_INTERVAL_SECONDS", 0)

    async def fake_fetch(url: str, params: dict | None = None) -> dict:
        return {"results": [{**SEARCH_RAW, "genres": ["Спорт"], "primaryGenreName": "Спорт"}]}

    monkeypatch.setattr(podcasts, "_fetch_json", fake_fetch)
    shelf = await podcasts.genre_shelf(db, "news", "Новости", ("новости",), (), ("новост",))
    assert shelf["key"] == "genre:news"
    assert len(shelf["shows"]) == 1


@pytest.mark.anyio
async def test_genre_shelf_merges_terms_dedupes_and_matches_by_genre_id(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    monkeypatch.setattr(podcasts, "APPLE_MIN_INTERVAL_SECONDS", 0)

    by_id_show = {
        **SEARCH_RAW,
        "collectionId": 401,
        "feedUrl": "https://example.test/a.xml",
        "genres": ["Что-то"],
        "primaryGenreName": "Что-то",
        "genreIds": ["1487", "26"],
    }
    by_word_show = {
        **SEARCH_RAW,
        "collectionId": 402,
        "feedUrl": "https://example.test/b.xml",
        "genres": ["История"],
        "primaryGenreName": "История",
        "genreIds": ["26"],
    }
    off_genre_show = {
        **SEARCH_RAW,
        "collectionId": 403,
        "feedUrl": "https://example.test/c.xml",
        "genres": ["Спорт"],
        "primaryGenreName": "Спорт",
        "genreIds": ["1545", "26"],
    }

    async def fake_fetch(url: str, params: dict | None = None) -> dict:
        term = (params or {}).get("term", "")
        if term == "история":
            return {"results": [by_id_show, off_genre_show]}
        if term == "historia":
            return {"results": [by_id_show, by_word_show]}
        return {"results": []}

    monkeypatch.setattr(podcasts, "_fetch_json", fake_fetch)
    shelf = await podcasts.genre_shelf(
        db, "history", "История", ("история", "historia"), ("1487",), ("истор",)
    )
    # Матч по genreId (401) и по слову (402); дубль между терминами убран, спорт отсеян.
    assert [show["id"] for show in shelf["shows"]] == ["pd_401", "pd_402"]


@pytest.mark.anyio
async def test_lookup_feed_resolves_and_caches(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    monkeypatch.setattr(podcasts, "APPLE_MIN_INTERVAL_SECONDS", 0)
    calls: list = []

    async def fake_fetch(url: str, params: dict | None = None) -> dict:
        calls.append((url, params))
        assert url == podcasts.APPLE_LOOKUP_URL
        assert params == {"id": "222", "country": "ru"}
        return {"results": [LOOKUP_RAW]}

    monkeypatch.setattr(podcasts, "_fetch_json", fake_fetch)
    item, feed_url = await podcasts.lookup_feed(db, "222")
    assert item["id"] == "pd_222"
    assert feed_url == "https://example.test/top.xml"
    assert len(calls) == 1
    _, feed_url_again = await podcasts.lookup_feed(db, "222")
    assert feed_url_again == "https://example.test/top.xml"
    assert len(calls) == 1


async def _insert_show(db: Path, *, feed_url: str = "https://example.test/rss.xml") -> None:
    with connect(db) as conn:
        podcasts.upsert_shows(conn, [podcasts.apple_show_item({**SEARCH_RAW, "feedUrl": feed_url})])


@pytest.mark.anyio
async def test_show_detail_fetches_feed_upserts_episodes_and_caches(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    await _insert_show(db)
    calls: list = []

    async def fake_fetch(url: str, etag: str | None, modified: str | None):
        calls.append((url, etag, modified))
        if len(calls) == 2:
            return podcasts.FeedResult(status=304)
        return podcasts.FeedResult(
            status=200,
            body=(FIXTURES / "russian_feed.xml").read_bytes(),
            etag='"etag-1"',
            last_modified="Mon, 21 Dec 2026 10:00:00 GMT",
        )

    monkeypatch.setattr(podcasts, "_fetch_feed", fake_fetch)
    detail = await podcasts.show_detail(db, "u1", "pd_111")
    assert detail["status"] == "ok"
    show = detail["show"]
    assert show["title"] == "История за час"
    assert show["author"] == "Иван Петров"
    assert show["description"] == "Подкаст о русской истории и культуре."
    assert show["is_favorite"] is False
    assert show["last_error"] is None
    episodes = detail["episodes"]
    assert [ep["title"] for ep in episodes] == ["Выпуск 3 — Москва", "Выпуск 1 — Начало"]
    assert episodes[0]["duration"] == 3723
    assert episodes[0]["duration_ms"] == 3723000
    assert episodes[0]["played"] is False
    assert episodes[0]["in_progress"] is False
    assert "audio_url" not in episodes[0]
    assert calls == [("https://example.test/rss.xml", None, None)]

    # Свежая лента не дёргает сеть повторно.
    await podcasts.show_detail(db, "u1", "pd_111")
    assert len(calls) == 1

    # force передаёт ETag/Last-Modified и понимает 304.
    forced = await podcasts.show_detail(db, "u1", "pd_111", force=True)
    assert len(calls) == 2
    assert calls[1][1] == '"etag-1"'
    assert calls[1][2] == "Mon, 21 Dec 2026 10:00:00 GMT"
    assert len(forced["episodes"]) == 2
    assert forced["refresh_error"] is None


@pytest.mark.anyio
async def test_show_detail_rejects_non_russian_feed(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    await _insert_show(db)

    async def fake_fetch(url: str, etag: str | None, modified: str | None):
        return podcasts.FeedResult(
            status=200, body=(FIXTURES / "non_russian_feed.xml").read_bytes()
        )

    monkeypatch.setattr(podcasts, "_fetch_feed", fake_fetch)
    with pytest.raises(podcasts.PodcastError, match="не русскоязычный"):
        await podcasts.show_detail(db, "u1", "pd_111")
    with connect(db) as conn:
        show = conn.execute("SELECT * FROM podcast_shows WHERE id = 'pd_111'").fetchone()
        episodes = conn.execute("SELECT COUNT(*) FROM podcast_episodes").fetchone()[0]
    assert show["rejected_lang"] == 1
    assert show["language"] == "en-US"
    assert episodes == 0


@pytest.mark.anyio
async def test_feed_failure_keeps_old_episodes_and_records_error(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    await _insert_show(db)

    async def good_fetch(url: str, etag: str | None, modified: str | None):
        return podcasts.FeedResult(
            status=200, body=(FIXTURES / "russian_feed.xml").read_bytes()
        )

    monkeypatch.setattr(podcasts, "_fetch_feed", good_fetch)
    await podcasts.show_detail(db, "u1", "pd_111")

    async def bad_fetch(url: str, etag: str | None, modified: str | None):
        raise podcasts.PodcastError("лента ответила HTTP 503")

    monkeypatch.setattr(podcasts, "_fetch_feed", bad_fetch)
    detail = await podcasts.show_detail(db, "u1", "pd_111", force=True)
    assert len(detail["episodes"]) == 2
    assert detail["refresh_error"] == "лента ответила HTTP 503"
    assert detail["show"]["last_error"] == "лента ответила HTTP 503"


@pytest.mark.anyio
async def test_feed_failure_without_cache_is_honest_error(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    await _insert_show(db)

    async def bad_fetch(url: str, etag: str | None, modified: str | None):
        raise podcasts.PodcastError("лента недоступна: ConnectError")

    monkeypatch.setattr(podcasts, "_fetch_feed", bad_fetch)
    with pytest.raises(podcasts.PodcastError):
        await podcasts.show_detail(db, "u1", "pd_111")
    with pytest.raises(podcasts.PodcastNotFound):
        await podcasts.show_detail(db, "u1", "pd_missing")


@pytest.mark.anyio
async def test_show_detail_uses_feed_title_when_apple_title_is_placeholder(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    with connect(db) as conn:
        podcasts.upsert_shows(
            conn,
            [
                {
                    "id": "pd_9",
                    "apple_id": "9",
                    "title": "Старое имя",
                    "author": None,
                    "cover_url": None,
                    "genres": [],
                    "feed_url": "https://example.test/rss.xml",
                }
            ],
        )
    async def fake_fetch(url: str, etag: str | None, modified: str | None):
        return podcasts.FeedResult(
            status=200, body=(FIXTURES / "russian_feed.xml").read_bytes()
        )

    monkeypatch.setattr(podcasts, "_fetch_feed", fake_fetch)
    detail = await podcasts.show_detail(db, "u1", "pd_9")
    assert detail["show"]["title"] == "История за час"
    assert len(detail["episodes"]) == 2


@pytest.mark.anyio
async def test_validate_public_https_url_rejects_insecure_and_private(monkeypatch):
    with pytest.raises(podcasts.PodcastError):
        await podcasts.validate_public_https_url("http://example.test/a.mp3")
    with pytest.raises(podcasts.PodcastError):
        await podcasts.validate_public_https_url("https://127.0.0.1/a.mp3")
    with pytest.raises(podcasts.PodcastError):
        await podcasts.validate_public_https_url("https://user:pass@example.test/a.mp3")
    monkeypatch.setattr(podcasts, "is_public_host", lambda host: _async_true())
    assert (
        await podcasts.validate_public_https_url("https://cdn.example.test/a.mp3")
        == "https://cdn.example.test/a.mp3"
    )


async def _async_true() -> bool:
    return True


async def _seed_show_with_episodes(db: Path, monkeypatch) -> None:
    await _insert_show(db)

    async def fake_fetch(url: str, etag: str | None, modified: str | None):
        return podcasts.FeedResult(
            status=200, body=(FIXTURES / "russian_feed.xml").read_bytes()
        )

    monkeypatch.setattr(podcasts, "_fetch_feed", fake_fetch)
    await podcasts.show_detail(db, "u1", "pd_111")


@pytest.mark.anyio
async def test_favorites_page_returns_unplayed_latest_and_isolates_users(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO users(id, username, display_name) VALUES('u1', 'user1', 'U1')"
        )
        conn.execute(
            "INSERT INTO users(id, username, display_name) VALUES('u2', 'user2', 'U2')"
        )
    await _seed_show_with_episodes(db, monkeypatch)

    with connect(db) as conn:
        assert podcasts.set_favorite(conn, "u1", "pd_111", True) is True
        # Повторный лайк идемпотентен.
        assert podcasts.set_favorite(conn, "u1", "pd_111", True) is True
        assert conn.execute(
            "SELECT COUNT(*) FROM podcast_favorites WHERE user_id = 'u1'"
        ).fetchone()[0] == 1

    page = podcasts.favorites_page(db, "u1")
    assert [show["id"] for show in page["shows"]] == ["pd_111"]
    assert page["shows"][0]["is_favorite"] is True
    assert [ep["title"] for ep in page["new_episodes"]] == [
        "Выпуск 3 — Москва",
        "Выпуск 1 — Начало",
    ]

    # Прослушанный выпуск (>=95%) уходит из «Новых», второй остаётся.
    first = page["new_episodes"][0]
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO podcast_progress(user_id, episode_id, position_ms, duration_ms) "
            "VALUES('u1', ?, ?, ?)",
            (first["id"], first["duration_ms"], first["duration_ms"]),
        )
    after = podcasts.favorites_page(db, "u1")
    assert [ep["title"] for ep in after["new_episodes"]] == ["Выпуск 1 — Начало"]

    # Чужой пользователь не видит ни избранного, ни новых выпусков.
    other = podcasts.favorites_page(db, "u2")
    assert other["shows"] == []
    assert other["new_episodes"] == []

    # Снятие лайка убирает шоу из избранного.
    with connect(db) as conn:
        podcasts.set_favorite(conn, "u1", "pd_111", False)
    assert podcasts.favorites_page(db, "u1")["shows"] == []


@pytest.mark.anyio
async def test_set_favorite_rejects_missing_and_non_russian_show(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO users(id, username, display_name) VALUES('u1', 'user1', 'U1')"
        )
        podcasts.upsert_shows(
            conn,
            [
                {
                    "id": "pd_bad",
                    "apple_id": "bad",
                    "title": "Bad",
                    "author": None,
                    "cover_url": None,
                    "genres": [],
                    "feed_url": "https://example.test/bad.xml",
                }
            ],
        )
        conn.execute("UPDATE podcast_shows SET rejected_lang = 1 WHERE id = 'pd_bad'")
        with pytest.raises(podcasts.PodcastNotFound):
            podcasts.set_favorite(conn, "u1", "pd_missing", True)
        with pytest.raises(podcasts.PodcastError, match="русскоязыч"):
            podcasts.set_favorite(conn, "u1", "pd_bad", True)


@pytest.mark.anyio
async def test_refresh_favorite_feeds_only_touches_favorites(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO users(id, username, display_name) VALUES('u1', 'user1', 'U1')"
        )
        for idx in ("1", "2", "3"):
            podcasts.upsert_shows(
                conn,
                [
                    {
                        "id": f"pd_{idx}",
                        "apple_id": idx,
                        "title": f"Шоу {idx}",
                        "author": None,
                        "cover_url": None,
                        "genres": [],
                        "feed_url": f"https://example.test/{idx}.xml",
                    }
                ],
            )
        conn.execute("INSERT INTO podcast_favorites(user_id, show_id) VALUES('u1', 'pd_1')")
        conn.execute("INSERT INTO podcast_favorites(user_id, show_id) VALUES('u1', 'pd_2')")

    seen: list[str] = []

    async def fake_refresh(db_path, show_id, *, force=False):
        seen.append(show_id)
        return {"updated": True, "error": None}

    monkeypatch.setattr(podcasts, "refresh_show", fake_refresh)
    summary = await podcasts.refresh_favorite_feeds(db)
    assert sorted(seen) == ["pd_1", "pd_2"]
    assert summary == {"checked": 2, "updated": 2, "errors": 0}


@pytest.mark.anyio
async def test_refresh_favorite_feeds_with_empty_favorites_is_noop(tmp_path):
    db = tmp_path / "dmu.db"
    init_db(db)
    assert await podcasts.refresh_favorite_feeds(db) == {
        "checked": 0,
        "updated": 0,
        "errors": 0,
    }


@pytest.mark.anyio
async def test_record_progress_clamps_and_checks_exact_95_percent(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO users(id, username, display_name) VALUES('u1', 'user1', 'U1')"
        )
    await _seed_show_with_episodes(db, monkeypatch)
    detail = await podcasts.show_detail(db, "u1", "pd_111")
    episode = detail["episodes"][0]

    with connect(db) as conn:
        exact = podcasts.record_progress(conn, "u1", episode["id"], 95000, 100000)
        assert exact["position_ms"] == 95000
        assert exact["played"] is True
        assert exact["in_progress"] is False

        under = podcasts.record_progress(conn, "u1", episode["id"], 94999, 100000)
        assert under["played"] is False
        assert under["in_progress"] is True

        negative = podcasts.record_progress(conn, "u1", episode["id"], -500, 100000)
        assert negative["position_ms"] == 0
        assert negative["played"] is False
        assert negative["in_progress"] is False

        huge = podcasts.record_progress(conn, "u1", episode["id"], 999999, 100000)
        assert huge["position_ms"] == 100000
        assert huge["played"] is True

        zero_duration = podcasts.record_progress(conn, "u1", episode["id"], 1000, 0)
        assert zero_duration["played"] is False
        assert zero_duration["in_progress"] is True

        with pytest.raises(podcasts.PodcastError):
            podcasts.record_progress(conn, "u1", episode["id"], "abc", 1000)
        with pytest.raises(podcasts.PodcastNotFound):
            podcasts.record_progress(conn, "u1", "pe_missing", 1000, 1000)

        # Без длительности плеера берётся длительность из ленты (2525 с).
        second = detail["episodes"][1]
        feed = podcasts.record_progress(conn, "u1", second["id"], 2525000, None)
        assert feed["played"] is True
        assert feed["duration_ms"] == 2525000


@pytest.mark.anyio
async def test_continue_page_only_in_progress_newest_first_and_isolated(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO users(id, username, display_name) VALUES('u1', 'user1', 'U1')"
        )
        conn.execute(
            "INSERT INTO users(id, username, display_name) VALUES('u2', 'user2', 'U2')"
        )
    await _seed_show_with_episodes(db, monkeypatch)
    detail = await podcasts.show_detail(db, "u1", "pd_111")
    first, second = detail["episodes"]

    with connect(db) as conn:
        podcasts.record_progress(conn, "u1", first["id"], 10000, 100000)
        podcasts.record_progress(conn, "u1", second["id"], 20000, 100000)
        conn.execute(
            "UPDATE podcast_progress SET updated_at = '2026-12-22 10:00:00' "
            "WHERE user_id = 'u1' AND episode_id = ?",
            (first["id"],),
        )
        conn.execute(
            "UPDATE podcast_progress SET updated_at = '2026-12-22 11:00:00' "
            "WHERE user_id = 'u1' AND episode_id = ?",
            (second["id"],),
        )

    page = podcasts.continue_page(db, "u1")
    assert [ep["id"] for ep in page["episodes"]] == [second["id"], first["id"]]
    assert page["episodes"][0]["in_progress"] is True
    assert page["episodes"][0]["show_title"] == "История за час"

    # Прослушанный (>=95%) в «Дослушать» не попадает.
    with connect(db) as conn:
        podcasts.record_progress(conn, "u1", second["id"], 95000, 100000)
    page = podcasts.continue_page(db, "u1")
    assert [ep["id"] for ep in page["episodes"]] == [first["id"]]

    # Чужой прогресс не виден.
    assert podcasts.continue_page(db, "u2")["episodes"] == []

    # Прогресс переживает refresh ленты.
    async def fake_fetch(url: str, etag: str | None, modified: str | None):
        return podcasts.FeedResult(
            status=200, body=(FIXTURES / "russian_feed.xml").read_bytes()
        )

    monkeypatch.setattr(podcasts, "_fetch_feed", fake_fetch)
    after = await podcasts.show_detail(db, "u1", "pd_111", force=True)
    by_id = {ep["id"]: ep for ep in after["episodes"]}
    assert by_id[first["id"]]["position_ms"] == 10000
    assert by_id[first["id"]]["in_progress"] is True
    assert by_id[second["id"]]["played"] is True


@pytest.mark.anyio
async def test_show_detail_paginates_episodes_and_returns_numbers(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    await _seed_show_with_episodes(db, monkeypatch)

    full = await podcasts.show_detail(db, "u1", "pd_111")
    assert full["episodes_total"] == 2
    assert full["has_more"] is False
    assert [ep["episode_number"] for ep in full["episodes"]] == [3, 1]

    first = await podcasts.show_detail(db, "u1", "pd_111", limit=1, offset=0)
    assert [ep["title"] for ep in first["episodes"]] == ["Выпуск 3 — Москва"]
    assert first["episodes"][0]["episode_number"] == 3
    assert first["episodes_total"] == 2
    assert first["has_more"] is True

    second = await podcasts.show_detail(db, "u1", "pd_111", limit=1, offset=1)
    assert [ep["title"] for ep in second["episodes"]] == ["Выпуск 1 — Начало"]
    assert second["has_more"] is False

    beyond = await podcasts.show_detail(db, "u1", "pd_111", limit=10, offset=5)
    assert beyond["episodes"] == []
    assert beyond["has_more"] is False


@pytest.mark.anyio
async def test_dismiss_progress_removes_only_own_episode(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    with connect(db) as conn:
        conn.execute(
            "INSERT INTO users(id, username, display_name) VALUES('u1', 'user1', 'U1')"
        )
        conn.execute(
            "INSERT INTO users(id, username, display_name) VALUES('u2', 'user2', 'U2')"
        )
    await _seed_show_with_episodes(db, monkeypatch)
    first, second = (await podcasts.show_detail(db, "u1", "pd_111"))["episodes"]

    with connect(db) as conn:
        podcasts.record_progress(conn, "u1", first["id"], 10000, 100000)
        podcasts.record_progress(conn, "u1", second["id"], 20000, 100000)
        podcasts.record_progress(conn, "u2", first["id"], 30000, 100000)

        assert podcasts.dismiss_progress(conn, "u1", first["id"]) is True
        assert podcasts.dismiss_progress(conn, "u1", first["id"]) is False
        with pytest.raises(podcasts.PodcastNotFound):
            podcasts.dismiss_progress(conn, "u1", "pe_missing")

    assert [ep["id"] for ep in podcasts.continue_page(db, "u1")["episodes"]] == [second["id"]]
    # Чужой прогресс не тронут.
    assert [ep["id"] for ep in podcasts.continue_page(db, "u2")["episodes"]] == [first["id"]]


@pytest.mark.anyio
async def test_fetch_feed_streams_feed_larger_than_old_limit(monkeypatch):
    monkeypatch.setattr(podcasts, "is_public_host", lambda host: _async_true())
    body = b"<rss><channel>" + b"x" * (6 * 1024 * 1024) + b"</channel></rss>"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers={"etag": '"big"'})

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=False
    )
    monkeypatch.setattr(podcasts, "_shared_client", lambda: client)
    try:
        result = await podcasts._fetch_feed("https://example.test/rss.xml", None, None)
        assert result.status == 200
        assert len(result.body or b"") == len(body)
        assert result.etag == '"big"'
    finally:
        await client.aclose()


@pytest.mark.anyio
async def test_fetch_feed_rejects_declared_and_streamed_oversize(monkeypatch):
    monkeypatch.setattr(podcasts, "is_public_host", lambda host: _async_true())
    monkeypatch.setattr(podcasts, "MAX_FEED_BYTES", 1024)

    def declared(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"",
            headers={"content-length": "2048"},
        )

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(declared), follow_redirects=False
    )
    monkeypatch.setattr(podcasts, "_shared_client", lambda: client)
    try:
        with pytest.raises(podcasts.PodcastError, match="слишком большая"):
            await podcasts._fetch_feed("https://example.test/rss.xml", None, None)
    finally:
        await client.aclose()

    def streamed(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 2048)

    client2 = httpx.AsyncClient(
        transport=httpx.MockTransport(streamed), follow_redirects=False
    )
    monkeypatch.setattr(podcasts, "_shared_client", lambda: client2)
    try:
        with pytest.raises(podcasts.PodcastError, match="слишком большая"):
            await podcasts._fetch_feed("https://example.test/rss.xml", None, None)
    finally:
        await client2.aclose()


@pytest.mark.anyio
async def test_fetch_json_follows_apple_redirect_and_reports_status(monkeypatch):
    """Регрессия: старый хост чартов уехал на 301, а общий клиент ходит без
    редиректов — главная подкастов падала с «Apple unavailable: HTTPStatusError»."""
    monkeypatch.setattr(podcasts, "APPLE_MIN_INTERVAL_SECONDS", 0)

    def handler(request: httpx.Request) -> httpx.Response:
        if "/old" in request.url.path:
            return httpx.Response(
                301,
                headers={
                    "Location": "https://rss.marketingtools.apple.com/new"
                },
            )
        if "/forbidden" in request.url.path:
            return httpx.Response(403, json={"error": "no"})
        return httpx.Response(200, json={"ok": True})

    # Клиент как в проде: follow_redirects=False на уровне клиента.
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=False
    )
    monkeypatch.setattr(podcasts, "_shared_client", lambda: client)
    try:
        payload = await podcasts._fetch_json(
            "https://rss.applemarketingtools.com/old"
        )
        assert payload == {"ok": True}
        with pytest.raises(podcasts.PodcastError, match="HTTP 403"):
            await podcasts._fetch_json("https://itunes.apple.com/forbidden")
    finally:
        await client.aclose()
    assert podcasts.APPLE_CHARTS_URL.startswith(
        "https://rss.marketingtools.apple.com/"
    )


@pytest.mark.anyio
async def test_home_shelves_survives_chart_failure(tmp_path, monkeypatch):
    db = tmp_path / "dmu.db"
    init_db(db)
    monkeypatch.setattr(podcasts, "APPLE_MIN_INTERVAL_SECONDS", 0)

    async def fake_fetch(url: str, params: dict | None = None) -> dict:
        if "marketingtools" in url:
            raise podcasts.PodcastError("Apple unavailable: HTTP 403")
        term = (params or {}).get("term", "")
        for key, title, queries, genre_ids, words in podcasts.GENRE_SHELVES:
            if term in queries:
                return {
                    "results": [
                        {
                            **SEARCH_RAW,
                            "collectionId": 300 + len(key),
                            "feedUrl": f"https://example.test/{key}.xml",
                            "genres": [title],
                            "primaryGenreName": title,
                        }
                    ]
                }
        return {"results": []}

    monkeypatch.setattr(podcasts, "_fetch_json", fake_fetch)
    result = await podcasts.home_shelves(db)
    assert result["status"] == "ok"
    keys = [shelf["key"] for shelf in result["shelves"]]
    assert "top_ru" not in keys
    assert keys == [f"genre:{item[0]}" for item in podcasts.GENRE_SHELVES]
