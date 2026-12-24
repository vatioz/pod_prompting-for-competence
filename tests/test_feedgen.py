from copy import deepcopy
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse
from xml.etree import ElementTree

import pytest

from app import config, feedgen, storage

ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"


def _parse_valid_rss(path):
    """Parse the feed and check the RSS 2.0 structure podcast clients rely on."""
    root = ElementTree.parse(path).getroot()
    assert root.tag == "rss" and root.attrib["version"] == "2.0"
    channels = root.findall("channel")
    assert len(channels) == 1
    channel = channels[0]
    for name in ("title", "link", "description"):
        assert channel.findtext(name)
    for item in channel.findall("item"):
        assert item.findtext("title")
        assert item.findtext("guid")
        parsedate_to_datetime(item.findtext("pubDate"))
        enclosure = item.find("enclosure")
        assert urlparse(enclosure.attrib["url"]).scheme in {"http", "https"}
        assert int(enclosure.attrib["length"]) > 0
        assert enclosure.attrib["type"]
    return channel


def _published_topic(tmp_path, prompt="Escaping & ordering", **audio):
    topic = storage.create_topic(prompt, True, False)
    media = tmp_path / "episode.mp3"
    media.write_bytes(b"audio")
    topic["variants"]["overview"].update(status="published", audio_path=str(media))
    topic["variants"]["overview"]["audio"].update(audio)
    return topic


def _render_item(tmp_path, topic, base_url="https://example.com"):
    path = feedgen.regenerate_feed(base_url, {"title": "Show", "description": "Desc"},
                                   state={"topics": [topic]}, output_path=tmp_path / "feed.xml")
    return _parse_valid_rss(path).find("item")


@pytest.mark.parametrize("suffix,mime", [(".mp3", "audio/mpeg"), (".m4a", "audio/mp4"), (".wav", "audio/wav"), (".raw", "application/octet-stream")])
def test_feed_enclosures_use_audio_mime_type(tmp_path, suffix, mime):
    topic = storage.create_topic("Escaping & ordering", True, False)
    audio = tmp_path / f"001_audio{suffix}"
    audio.write_bytes(b"audio")
    topic["variants"]["overview"].update(status="published", audio_path=str(audio))
    path = feedgen.regenerate_feed("https://example.com/", {"title": "Title & more", "description": "Description <detail>"},
                                   state={"topics": [topic]}, output_path=tmp_path / "feed.xml")
    channel = _parse_valid_rss(path)
    assert channel.findtext("title") == "Title & more"
    item = channel.find("item")
    assert item.findtext("title") == storage.topic_variant_title(topic, "overview")
    assert item.find("enclosure").attrib == {"url": f"https://example.com/audio/{audio.name}", "length": "5", "type": mime}


@pytest.mark.parametrize("stored_suffix,actual_suffix", [(".mp3", ".mp3"), (".wav", ".mp3"), (".mp3", ".wav")])
def test_feed_resolves_relocated_and_legacy_audio(tmp_path, stored_suffix, actual_suffix):
    config.ensure_runtime_dirs()
    actual = config.GENERATED_AUDIO_DIR / f"relocated{actual_suffix}"
    actual.write_bytes(b"media")
    assert feedgen._resolve_audio_file(str(tmp_path / "old" / f"relocated{stored_suffix}")) == actual


def test_feed_omits_deleted_and_missing_media_topics(tmp_path):
    topic = storage.create_topic("feed filtering", True, False)
    variant = topic["variants"]["overview"]
    variant.update(status="published", audio_path=None)
    assert feedgen._published_items({"topics": [topic]}, "https://example.com") == []
    variant["audio_path"] = str(tmp_path / "missing.mp3")
    assert feedgen._published_items({"topics": [topic]}, "https://example.com") == []
    media = tmp_path / "present.mp3"
    media.write_bytes(b"audio")
    variant["audio_path"] = str(media)
    topic["deleted"] = True
    assert feedgen._published_items({"topics": [topic]}, "https://example.com") == []


def test_feed_sorts_newest_first_and_honors_explicit_media_url(tmp_path):
    topic = storage.create_topic("feed ordering", True, False)
    media = tmp_path / "audio.mp3"
    media.write_bytes(b"audio")
    older = deepcopy(topic)
    newer = deepcopy(topic)
    older["id"], newer["id"] = "older", "newer"
    for row, date in [(older, "2025-01-01T00:00:00Z"), (newer, "2025-01-02T00:00:00Z")]:
        row["variants"]["overview"].update(audio_path=str(media), publish={"status": "done", "completed_at": date,
                                                                         "public_url": "https://cdn.example.com/media.mp3"})
    items = feedgen._published_items({"topics": [older, newer]}, "https://preview.example.com")
    assert [item["guid"] for item in items] == ["newer-overview", "older-overview"]
    assert all(item["media_url"] == "https://cdn.example.com/media.mp3" for item in items)


RESEARCH = """## Topic Statement
Prompt **caching** reuses a [shared prefix](https://example.com/x) & cuts <latency>.

## Key Concepts
- Not part of the description.

## Source Notes
- Azure docs: https://learn.example.com/caching?a=1&b=2.
- [Quoted "guide"](https://blog.example.com/post)
- https://learn.example.com/caching?a=1&b=2
- Tracker: javascript:alert(1)
- example.org \u2014 https://example.org/notes
"""


def test_feed_description_uses_research_summary_and_escaped_source_links(tmp_path):
    research = tmp_path / "research.md"
    research.write_text(RESEARCH, encoding="utf-8")
    topic = _published_topic(tmp_path, prompt='Caching <prompts> & "tokens"\x01')
    topic["research"]["path"] = str(research)

    item = _render_item(tmp_path, topic)

    description = ElementTree.fromstring(f"<div>{item.findtext('description')}</div>")
    paragraphs = [p.text for p in description.findall("p")]
    assert paragraphs == [
        'Auto-generated overview episode for: Caching <prompts> & "tokens"',
        "Framing: Software engineering",
        "Prompt caching reuses a shared prefix & cuts <latency>.",
        "Sources:",
    ]
    links = [(a.text, a.attrib["href"]) for a in description.iter("a")]
    assert links == [
        ("Azure docs", "https://learn.example.com/caching?a=1&b=2"),
        ('Quoted "guide"', "https://blog.example.com/post"),
        ("example.org", "https://example.org/notes"),
    ]


def test_feed_description_falls_back_to_prompt_when_research_is_missing(tmp_path):
    topic = _published_topic(tmp_path)
    topic["research"]["path"] = str(tmp_path / "gone.md")
    assert _render_item(tmp_path, topic).findtext("description") == (
        "<p>Auto-generated overview episode for: Escaping &amp; ordering</p><p>Framing: Software engineering</p>"
    )


def test_feed_shows_news_framing_and_dated_title(tmp_path):
    topic = storage.create_topic("AI news", True, False, framing="news")
    media = tmp_path / "episode.mp3"
    media.write_bytes(b"audio")
    topic["variants"]["overview"].update(status="published", audio_path=str(media))

    item = _render_item(tmp_path, topic)

    assert item.findtext("title") == f"Episode 001 — AI news — {storage.topic_date(topic)} — Overview"
    assert "<p>Framing: News report</p>" in item.findtext("description")


def test_feed_shows_raw_id_for_a_framing_removed_from_the_catalog(tmp_path):
    topic = _published_topic(tmp_path)
    topic["user_inputs"]["framing"] = "retired"
    item = _render_item(tmp_path, topic)
    assert item.findtext("title") == "Episode 001 — Escaping & ordering — Overview"
    assert "<p>Framing: retired</p>" in item.findtext("description")


def test_feed_reads_relocated_research_and_caps_summary_and_sources(tmp_path):
    config.ensure_runtime_dirs()
    sources = "\n".join(f"- https://example.com/{n}" for n in range(feedgen.MAX_SOURCE_LINKS + 3))
    (config.GENERATED_RESEARCH_DIR / "moved.md").write_text(
        f"## Topic Statement\n{'word ' * 400}\n\n## Source Notes\n{sources}\n", encoding="utf-8")
    topic = _published_topic(tmp_path)
    topic["research"]["path"] = str(tmp_path / "old" / "moved.md")

    description = ElementTree.fromstring(f"<div>{_render_item(tmp_path, topic).findtext('description')}</div>")

    summary = description.findall("p")[2].text
    assert summary.endswith("word\u2026") and len(summary) <= feedgen.MAX_SUMMARY_CHARS + 1
    assert len(list(description.iter("a"))) == feedgen.MAX_SOURCE_LINKS


@pytest.mark.parametrize("duration_seconds,expected", [(61.234, "00:01:01"), (3725.4, "01:02:05"), (0.2, "00:00:01"),
                                                       (None, None), (0, None), (True, None), ("90", None)])
def test_feed_includes_duration_only_from_reported_metadata(tmp_path, duration_seconds, expected):
    item = _render_item(tmp_path, _published_topic(tmp_path, duration_seconds=duration_seconds))
    assert item.findtext(f"{ITUNES}duration") == expected


def test_feed_escapes_quotes_in_url_attributes(tmp_path):
    topic = _published_topic(tmp_path)
    topic["variants"]["overview"]["publish"]["public_url"] = 'https://cdn.example.com/a"b&c.mp3'
    assert _render_item(tmp_path, topic).find("enclosure").attrib["url"] == 'https://cdn.example.com/a"b&c.mp3'

def test_feed_description_shows_the_period(tmp_path):
    topic = _published_topic(tmp_path)
    topic["period"] = {"start": "2026-12-09", "end": "2026-12-16"}
    assert "<p>Period: 2026-12-09 to 2026-12-16</p>" in _render_item(tmp_path, topic).findtext("description")
