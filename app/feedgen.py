from __future__ import annotations

from datetime import datetime
import html
from pathlib import Path
import re
from xml.sax.saxutils import escape as _xml_escape

from .config import GENERATED_AUDIO_DIR, GENERATED_FEED_PATH, GENERATED_RESEARCH_DIR, podcast_artwork_public_url
from .framings import load_framings
from .script_writer import spoken_text_from_markdown
from .storage import load_state, topic_variant_title

RFC822 = "%a, %d %b %Y %H:%M:%S GMT"
MAX_SUMMARY_CHARS = 600
MAX_SOURCE_LINKS = 10

_INVALID_XML_CHARS_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_SECTION_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^\s)]+)\)")
_BARE_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
_SOURCE_TITLE_TRIM = " \t-*+:–—|"


def _text(value) -> str:
    return _xml_escape(_INVALID_XML_CHARS_RE.sub("", str(value)))


def _attr(value) -> str:
    return _xml_escape(_INVALID_XML_CHARS_RE.sub("", str(value)), {'"': "&quot;"})


def _mime_type_for_audio(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".mp3":
        return "audio/mpeg"
    if suffix == ".m4a":
        return "audio/mp4"
    if suffix == ".wav":
        return "audio/wav"
    return "application/octet-stream"


def _resolve_audio_file(audio_path: str | None) -> Path | None:
    if not audio_path:
        return None
    stored = Path(audio_path)
    candidates = [stored]
    if stored.name:
        candidates.append(GENERATED_AUDIO_DIR / stored.name)
        if stored.suffix.lower() == ".wav":
            candidates.append(GENERATED_AUDIO_DIR / f"{stored.stem}.mp3")
        elif stored.suffix.lower() == ".mp3":
            candidates.append(GENERATED_AUDIO_DIR / f"{stored.stem}.wav")
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _default_title(topic: dict, variant_name: str) -> str:
    return topic_variant_title(topic, variant_name)


def _publish_ready(variant: dict) -> bool:
    publish = variant.get("publish") or {}
    return publish.get("status") == "done" or variant.get("status") == "published"


def _media_url_for_item(base_url: str, variant: dict, audio_file: Path) -> str:
    publish = variant.get("publish") or {}
    public_url = publish.get("public_url")
    if public_url:
        return public_url
    return f"{base_url.rstrip('/')}/audio/{audio_file.name}"


def _published_items(state: dict, base_url: str) -> list[dict]:
    items = []
    for topic in state["topics"]:
        if topic.get("deleted"):
            continue
        for variant_name, variant in topic["variants"].items():
            if not variant["enabled"] or not _publish_ready(variant):
                continue
            audio_path = variant.get("audio_path") or ((variant.get("audio") or {}).get("path"))
            audio_file = _resolve_audio_file(audio_path)
            if not audio_file:
                continue
            publish = variant.get("publish") or {}
            completed_at = publish.get("completed_at") or variant.get("published_at") or topic["updated_at"]
            items.append(
                {
                    "guid": f"{topic['id']}-{variant_name}",
                    "title": variant.get("published_title") or _default_title(topic, variant_name),
                    "description": _episode_description(topic, variant_name),
                    "published_at": completed_at,
                    "audio_file": audio_file,
                    "media_url": _media_url_for_item(base_url, variant, audio_file),
                    "duration": _itunes_duration((variant.get("audio") or {}).get("duration_seconds")),
                }
            )
    items.sort(key=lambda item: item["published_at"], reverse=True)
    return items


def _episode_description(topic: dict, variant_name: str) -> str:
    """Return an HTML episode description built from the topic and its research artifact."""
    research = _read_research_markdown(topic)
    parts = [
        f"<p>Auto-generated {html.escape(variant_name.replace('_', ' '))} episode for: {html.escape(str(topic['prompt']))}</p>",
        f"<p>Framing: {html.escape(load_framings().label_for(topic))}</p>",
    ]
    period = topic.get("period")
    if period:
        parts.append(f"<p>Period: {html.escape(period['start'])} to {html.escape(period['end'])}</p>")
    summary = _research_summary(research)
    if summary:
        parts.append(f"<p>{html.escape(summary)}</p>")
    sources = _research_sources(research)
    if sources:
        links = "".join(f'<li><a href="{html.escape(url)}">{html.escape(title)}</a></li>' for title, url in sources)
        parts.append(f"<p>Sources:</p><ul>{links}</ul>")
    return "".join(parts)


def _read_research_markdown(topic: dict) -> str:
    stored = (topic.get("research") or {}).get("path")
    if not stored:
        return ""
    stored_path = Path(stored)
    for candidate in (stored_path, GENERATED_RESEARCH_DIR / stored_path.name):
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8", errors="replace")
    return ""


def _markdown_section(markdown: str, title: str) -> str:
    headings = list(_SECTION_HEADING_RE.finditer(markdown))
    for index, heading in enumerate(headings):
        if heading.group(1).strip().lower() == title.lower():
            end = headings[index + 1].start() if index + 1 < len(headings) else len(markdown)
            return markdown[heading.end():end]
    return ""


def _research_summary(research: str) -> str:
    summary = " ".join(spoken_text_from_markdown(_markdown_section(research, "Topic Statement")).split())
    if len(summary) <= MAX_SUMMARY_CHARS:
        return summary
    return summary[:MAX_SUMMARY_CHARS].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _research_sources(research: str) -> list[tuple[str, str]]:
    """Return (title, url) pairs for http(s) links listed under Source Notes, deduplicated by URL."""
    sources: dict[str, str] = {}
    for line in _markdown_section(research, "Source Notes").splitlines():
        found = [(title.strip(), url) for title, url in _MARKDOWN_LINK_RE.findall(line)]
        if not found:
            match = _BARE_URL_RE.search(line)
            if match:
                url = match.group(0).rstrip(".,;:")
                found = [(line[:match.start()].strip(_SOURCE_TITLE_TRIM), url)]
        for title, url in found:
            if url not in sources:
                sources[url] = title or url
    return [(title, url) for url, title in sources.items()][:MAX_SOURCE_LINKS]


def _itunes_duration(duration_seconds) -> str | None:
    """Format provider-reported audio duration; never estimate a missing one."""
    if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, (int, float)) or duration_seconds <= 0:
        return None
    total = max(1, round(duration_seconds))
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def regenerate_feed(base_url: str, podcast_config: dict, *, state: dict | None = None, output_path: Path | None = None) -> Path:
    state = state or load_state()
    items = _published_items(state, base_url)
    feed_url = f"{base_url.rstrip('/')}/feed.xml"
    artwork_url = podcast_artwork_public_url({"podcast": podcast_config}, base_url)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">',
        '  <channel>',
        f"    <title>{_text(podcast_config['title'])}</title>",
        f"    <link>{_text(feed_url)}</link>",
        f"    <description>{_text(podcast_config['description'])}</description>",
        f"    <language>{_text(podcast_config.get('language', 'en-us'))}</language>",
        f"    <itunes:author>{_text(podcast_config.get('author', 'Unknown'))}</itunes:author>",
        f"    <itunes:summary>{_text(podcast_config['description'])}</itunes:summary>",
        '    <itunes:explicit>false</itunes:explicit>',
    ]
    if artwork_url:
        parts.extend(
            [
                f'    <itunes:image href="{_attr(artwork_url)}" />',
                '    <image>',
                f"      <url>{_text(artwork_url)}</url>",
                f"      <title>{_text(podcast_config['title'])}</title>",
                f"      <link>{_text(feed_url)}</link>",
                '    </image>',
            ]
        )
    for item in items:
        pub_dt = datetime.fromisoformat(item["published_at"].replace("Z", "+00:00"))
        audio_file = item["audio_file"]
        mime_type = _mime_type_for_audio(audio_file)
        parts.extend(
            [
                '    <item>',
                f"      <title>{_text(item['title'])}</title>",
                f"      <description>{_text(item['description'])}</description>",
                f"      <pubDate>{pub_dt.strftime(RFC822)}</pubDate>",
                f"      <guid isPermaLink=\"false\">{_text(item['guid'])}</guid>",
                f"      <enclosure url=\"{_attr(item['media_url'])}\" length=\"{audio_file.stat().st_size}\" type=\"{mime_type}\" />",
            ]
        )
        if item["duration"]:
            parts.append(f"      <itunes:duration>{item['duration']}</itunes:duration>")
        parts.append('    </item>')
    parts.extend(['  </channel>', '</rss>', ''])
    feed_path = output_path or GENERATED_FEED_PATH
    feed_path.parent.mkdir(parents=True, exist_ok=True)
    feed_path.write_text("\n".join(parts), encoding="utf-8")
    return feed_path
