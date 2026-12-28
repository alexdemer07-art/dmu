from __future__ import annotations

from pathlib import Path

import pytest

from app.podcast_rss import (
    PodcastRssError,
    clean_text,
    is_russian_feed,
    parse_duration,
    parse_feed,
    stable_episode_id,
)

FIXTURES = Path(__file__).parent / "fixtures" / "podcasts"


def test_parse_feed_extracts_show_and_audio_episodes() -> None:
    feed = parse_feed((FIXTURES / "russian_feed.xml").read_bytes(), show_id="pd_1")

    assert feed.title == "История за час"
    assert feed.author == "Иван Петров"
    assert feed.language == "ru-RU"
    assert feed.cover_url == "https://img.example.test/show.jpg"
    assert feed.description == "Подкаст о русской истории и культуре."
    # видео-enclosure, дубль guid и item без enclosure отброшены
    assert [ep.guid for ep in feed.episodes] == ["ep-3", "ep-1"]
    first, second = feed.episodes
    assert first.title == "Выпуск 3 — Москва"
    assert first.description == "Третий & заключительный выпуск."
    assert first.published_at == "2026-12-21T07:00:00Z"
    assert first.duration == 3723
    assert first.audio_url == "https://cdn.example.test/ep3.mp3"
    assert first.mime == "audio/mpeg"
    assert first.size == 12345678
    assert first.cover_url == "https://img.example.test/show.jpg"
    assert second.duration == 2525
    assert second.published_at == "2026-12-19T08:05:00Z"
    assert second.id == stable_episode_id("pd_1", "ep-1", second.audio_url)


def test_stable_episode_id_uses_guid_then_audio_url() -> None:
    a = stable_episode_id("pd_1", "guid-1", "https://cdn.example.test/a.mp3")
    b = stable_episode_id("pd_1", "guid-1", "https://cdn.example.test/other.mp3")
    assert a == b

    c = stable_episode_id("pd_1", None, "https://cdn.example.test/a.mp3")
    d = stable_episode_id("pd_1", None, "https://cdn.example.test/a.mp3")
    assert c == d
    assert c != a
    assert c.startswith("pe_")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("3723", 3723),
        ("1:02:03", 3723),
        ("42:05", 2525),
        ("00:00:30", 30),
        ("12.5", 12),
        ("", None),
        ("0", None),
        ("bad", None),
        ("1:99:00", None),
        (None, None),
    ],
)
def test_parse_duration(raw: str | None, expected: int | None) -> None:
    assert parse_duration(raw) == expected


def test_parse_pub_date_accepts_iso_and_rfc822() -> None:
    feed = parse_feed((FIXTURES / "russian_feed.xml").read_text(encoding="utf-8"), show_id="pd_1")
    assert feed.episodes[1].published_at == "2026-12-19T08:05:00Z"

    xml = """<rss><channel><title>Т</title><description>О</description>
      <item><title>В</title><guid>g</guid><pubDate>bad date</pubDate>
      <enclosure url="https://cdn.example.test/a.mp3" type="audio/mpeg"/></item>
    </channel></rss>"""
    parsed = parse_feed(xml, show_id="pd_x")
    assert parsed.episodes[0].published_at is None


@pytest.mark.parametrize(
    ("language", "title", "description", "expected"),
    [
        ("ru", "Title", "Desc", True),
        ("ru-RU", "Title", "Desc", True),
        ("russian", "Title", "Desc", True),
        ("RU_ru", "Title", "Desc", True),
        ("en", "Русский", "Русское", False),
        ("uk", "Русский", "Русское", False),
        (None, "Русский подкаст", "Описание по-русски", True),
        ("", "Русский подкаст", "Описание по-русски", True),
        ("und", "Русский подкаст", "Описание по-русски", True),
        (None, "Русский подкаст", "English description only", False),
        (None, "English title", "Русское описание", False),
        (None, "English title", "English description", False),
    ],
)
def test_is_russian_feed(language: str | None, title: str, description: str, expected: bool) -> None:
    assert is_russian_feed(language, title, description) is expected


def test_non_russian_feed_is_rejected() -> None:
    feed = parse_feed((FIXTURES / "non_russian_feed.xml").read_bytes(), show_id="pd_2")
    assert is_russian_feed(feed.language, feed.title, feed.description) is False


def test_parse_feed_rejects_broken_xml_and_missing_channel() -> None:
    with pytest.raises(PodcastRssError):
        parse_feed(b"<rss><channel>", show_id="pd_1")
    with pytest.raises(PodcastRssError):
        parse_feed("<feed></feed>", show_id="pd_1")
    with pytest.raises(PodcastRssError):
        parse_feed("   ", show_id="pd_1")


def test_feed_limits_episodes_and_truncates_defaults() -> None:
    items = "".join(
        f"""<item><title>Выпуск {i}</title><guid>g{i}</guid>
        <description>{'я' * 5000}</description>
        <enclosure url="https://cdn.example.test/{i}.mp3" type="audio/mpeg"/></item>"""
        for i in range(520)
    )
    xml = f"<rss><channel><title>Т</title><language>ru</language>{items}</channel></rss>"
    feed = parse_feed(xml, show_id="pd_big")
    assert len(feed.episodes) == 500
    assert len(feed.episodes[0].description or "") <= 4000
    assert feed.episodes[0].description.endswith("…")
    assert feed.episodes[0].title == "Выпуск 0"


def test_audio_enclosure_without_mime_is_kept_unless_video_extension() -> None:
    xml = """<rss><channel><title>Т</title><language>ru</language>
      <item><title>А</title><guid>a</guid>
        <enclosure url="https://cdn.example.test/a.mp3" length="10"/></item>
      <item><title>Б</title><guid>b</guid>
        <enclosure url="https://cdn.example.test/b.mp4" length="10"/></item>
    </channel></rss>"""
    feed = parse_feed(xml, show_id="pd_t")
    assert [ep.guid for ep in feed.episodes] == ["a"]


def test_parse_feed_extracts_episode_number_from_itunes_or_title() -> None:
    xml = """<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
      <channel><title>Т</title><language>ru</language>
      <item><title>Про что-то важное</title><guid>a</guid>
        <itunes:episode>12</itunes:episode>
        <enclosure url="https://cdn.example.test/a.mp3" type="audio/mpeg"/></item>
      <item><title>Выпуск 7 — про тест</title><guid>b</guid>
        <enclosure url="https://cdn.example.test/b.mp3" type="audio/mpeg"/></item>
      <item><title>Бонус без номера</title><guid>c</guid>
        <itunes:episode>0</itunes:episode>
        <enclosure url="https://cdn.example.test/c.mp3" type="audio/mpeg"/></item>
      <item><title>#42 Ответы на вопросы</title><guid>d</guid>
        <enclosure url="https://cdn.example.test/d.mp3" type="audio/mpeg"/></item>
    </channel></rss>"""
    feed = parse_feed(xml, show_id="pd_num")
    assert [ep.episode_number for ep in feed.episodes] == [12, 7, None, 42]


def test_parse_feed_handles_large_feed() -> None:
    big_description = "я" * 12_000
    items = "".join(
        f"""<item><title>Выпуск {i}</title><guid>g{i}</guid>
        <description>{big_description}</description>
        <enclosure url="https://cdn.example.test/{i}.mp3" type="audio/mpeg"/></item>"""
        for i in range(450)
    )
    xml = f"<rss><channel><title>Большой</title><language>ru</language>{items}</channel></rss>"
    assert len(xml.encode("utf-8")) > 5 * 1024 * 1024
    feed = parse_feed(xml, show_id="pd_big2")
    assert len(feed.episodes) == 450
    assert feed.episodes[0].title == "Выпуск 0"
    assert len(feed.episodes[0].description or "") <= 4000


def test_clean_text_handles_html_and_empty() -> None:
    assert clean_text("<p>Привет &amp;   пока</p>") == "Привет & пока"
    assert clean_text("   ") is None
    assert clean_text(None) is None
