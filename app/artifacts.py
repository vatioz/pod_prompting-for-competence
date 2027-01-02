from __future__ import annotations

from pathlib import Path

from . import config, storage
from .framings import load_framings


VALID_VARIANTS = ("overview", "deep_dive")
MAX_TOPICS_LIMIT = 100


def _resolve_artifact_file(raw_path: str | None, fallback_dir: Path) -> Path | None:
    if not raw_path:
        return None
    stored = Path(raw_path)
    if stored.is_file():
        return stored
    fallback = fallback_dir / stored.name
    return fallback if fallback.is_file() else None


def resolve_research_file(topic: dict) -> Path | None:
    return _resolve_artifact_file((topic.get("research") or {}).get("path"), config.GENERATED_RESEARCH_DIR)


def resolve_variant_script_file(topic: dict, variant_name: str) -> Path | None:
    if variant_name not in VALID_VARIANTS:
        return None
    variant = (topic.get("variants") or {}).get(variant_name) or {}
    raw_path = (variant.get("script") or {}).get("path") or variant.get("script_path")
    return _resolve_artifact_file(raw_path, config.GENERATED_SCRIPTS_DIR)


def resolve_variant_audio_file(topic: dict, variant_name: str) -> Path | None:
    if variant_name not in VALID_VARIANTS:
        return None
    variant = (topic.get("variants") or {}).get(variant_name) or {}
    raw_path = (variant.get("audio") or {}).get("path") or variant.get("audio_path")
    return _resolve_artifact_file(raw_path, config.GENERATED_AUDIO_DIR)


def read_research_text(topic: dict) -> str | None:
    path = resolve_research_file(topic)
    if not path:
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def read_variant_script_text(topic: dict, variant_name: str) -> str | None:
    path = resolve_variant_script_file(topic, variant_name)
    if not path:
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def _topic_framing_id(topic: dict) -> str:
    stored = ((topic.get("user_inputs") or {}).get("framing") or "").strip()
    return stored or load_framings().default.id


def filter_topics(
    *,
    framing: str | None = None,
    status: str | None = None,
    external_ref: str | None = None,
    limit: int = 20,
) -> list[dict]:
    if limit < 1 or limit > MAX_TOPICS_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_TOPICS_LIMIT}")

    framing_filter = (framing or "").strip()
    if framing_filter:
        framing_filter = load_framings().get(framing_filter).id
    status_filter = (status or "").strip()
    ref_filter = (external_ref or "").strip()

    matched: list[dict] = []
    for topic in storage.list_topics():
        if framing_filter and _topic_framing_id(topic) != framing_filter:
            continue
        if status_filter and topic.get("status") != status_filter:
            continue
        if ref_filter and topic.get("external_ref") != ref_filter:
            continue
        matched.append(topic)
        if len(matched) >= limit:
            break
    return matched


def topic_summary(topic: dict) -> dict:
    topic_id = topic["id"]
    research = topic.get("research") or {}
    research_available = resolve_research_file(topic) is not None
    variants_summary: dict[str, dict] = {}
    for name in VALID_VARIANTS:
        variant = (topic.get("variants") or {}).get(name) or {}
        script = variant.get("script") or {}
        audio = variant.get("audio") or {}
        publish = variant.get("publish") or {}
        audio_revision = int(variant.get("audio_revision") or 1)
        script_available = resolve_variant_script_file(topic, name) is not None
        audio_available = resolve_variant_audio_file(topic, name) is not None
        variants_summary[name] = {
            "enabled": bool(variant.get("enabled")),
            "status": variant.get("status") or "disabled",
            "published_title": variant.get("published_title"),
            "audio_revision": audio_revision,
            "script": {
                "status": script.get("status") or "disabled",
                "available": script_available,
                "model": script.get("model"),
                "url": f"/api/topics/{topic_id}/variants/{name}/script" if script_available else None,
            },
            "audio": {
                "status": audio.get("status") or "disabled",
                "available": audio_available,
                "duration_seconds": audio.get("duration_seconds"),
                "url": f"/topics/{topic_id}/variants/{name}/audio?r={audio_revision}" if audio_available else None,
            },
            "publish": {
                "status": publish.get("status") or "disabled",
                "public_url": publish.get("public_url"),
                "completed_at": publish.get("completed_at"),
            },
        }

    return {
        "id": topic_id,
        "episode_number": topic["episode_number"],
        "episode_label": storage.topic_episode_label(topic),
        "prompt": topic["prompt"],
        "framing": _topic_framing_id(topic),
        "instructions": (topic.get("user_inputs") or {}).get("instructions") or "",
        "period": topic.get("period"),
        "external_ref": topic.get("external_ref"),
        "status": topic["status"],
        "created_at": topic["created_at"],
        "updated_at": topic["updated_at"],
        "research": {
            "status": research.get("status") or "queued",
            "available": research_available,
            "url": f"/api/topics/{topic_id}/research" if research_available else None,
        },
        "variants": variants_summary,
    }
