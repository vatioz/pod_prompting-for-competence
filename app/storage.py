from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import os
import re
import tempfile
import threading
import uuid

import yaml

from .config import TOPICS_PATH
from .framings import load_framings

DEFAULT_STATE = {"topics": []}

# Serializes load-modify-save cycles between the web request threads and the worker
# thread. It only covers this process: a second app or worker process sharing the same
# topics.yaml can still overwrite updates. Never hold it across network calls.
_STATE_LOCK = threading.RLock()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


EPISODE_NUMBER_WIDTH = 3
EPISODE_NUMBER_RE = re.compile(r"(?<!\d)(\d{3,})(?=_)")


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or f"topic-{uuid.uuid4().hex[:8]}"


def format_episode_number(value: int) -> str:
    number = int(value)
    if number < 1:
        raise ValueError("Episode numbers must be positive integers")
    return f"{number:0{EPISODE_NUMBER_WIDTH}d}"


def topic_episode_label(topic: dict) -> str:
    return f"Episode {format_episode_number(_topic_episode_number(topic))}"


def topic_variant_title(topic: dict, variant_name: str) -> str:
    label = "Overview" if variant_name == "overview" else "Deep Dive"
    parts = [topic_episode_label(topic), topic["prompt"]]
    if _has_dated_titles(topic):
        parts.append(topic_date(topic))
    parts.append(label)
    return " — ".join(parts)


def topic_date(topic: dict) -> str:
    """Local calendar date the topic was submitted, as YYYY-MM-DD."""
    created_at = str(topic.get("created_at") or "")
    try:
        return datetime.fromisoformat(created_at).astimezone().date().isoformat()
    except ValueError:
        return created_at[:10]


def _has_dated_titles(topic: dict) -> bool:
    try:
        return load_framings().for_topic(topic).dated_titles
    except ValueError:
        # An unknown framing fails the research and script stages; titles stay undated.
        return False


def topic_artifact_stem(topic: dict, variant_name: str | None = None) -> str:
    prefix = f"{format_episode_number(_topic_episode_number(topic))}_{topic['slug']}"
    return f"{prefix}-{variant_name}-{topic['id']}" if variant_name else f"{prefix}-{topic['id']}"


def load_state() -> dict:
    if not TOPICS_PATH.exists():
        return deepcopy(DEFAULT_STATE)
    with TOPICS_PATH.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if "topics" not in data or not isinstance(data["topics"], list):
        data["topics"] = []
    data["topics"] = _normalize_topics(data["topics"])
    return data


def save_state(state: dict) -> None:
    normalized = {"topics": _normalize_topics(state.get("topics", []))}
    TOPICS_PATH.parent.mkdir(parents=True, exist_ok=True)

    fd, temp_path = tempfile.mkstemp(prefix=f".{TOPICS_PATH.name}.", suffix=".tmp", dir=str(TOPICS_PATH.parent))
    temp_file = Path(temp_path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            yaml.safe_dump(normalized, handle, sort_keys=False, allow_unicode=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_file, TOPICS_PATH)
    except Exception:
        if temp_file.exists():
            temp_file.unlink()
        raise


def list_topics(limit: int | None = None, *, include_deleted: bool = False) -> list[dict]:
    state = load_state()
    topics = list(reversed(state["topics"]))
    if not include_deleted:
        topics = [topic for topic in topics if not topic.get("deleted")]
    return topics[:limit] if limit else topics


def get_topic(topic_id: str) -> dict | None:
    state = load_state()
    for topic in state["topics"]:
        if topic["id"] == topic_id:
            return topic
    return None


def create_topic(prompt: str, overview: bool, deep_dive: bool, instructions: str = "", framing: str = "") -> dict:
    cleaned = prompt.strip()
    if not cleaned:
        raise ValueError("Prompt is required")
    if not overview and not deep_dive:
        raise ValueError("Select at least one episode variant")
    # Store the resolved id so a later change of the default framing does not reframe old topics.
    framing_id = load_framings().get(framing.strip()).id

    with _STATE_LOCK:
        state = load_state()
        next_episode_number = max((int(item["episode_number"]) for item in state["topics"]), default=0) + 1
        user_inputs = {"instructions": instructions, "framing": framing_id}
        normalized = _normalize_topic(_new_topic(cleaned, next_episode_number, overview, deep_dive, user_inputs))
        state["topics"].append(normalized)
        save_state(state)
    return normalized


def _new_topic(cleaned: str, episode_number: int, overview: bool, deep_dive: bool, user_inputs: dict) -> dict:
    return {
        "id": uuid.uuid4().hex[:10],
        "episode_number": episode_number,
        "slug": slugify(cleaned)[:80],
        "prompt": cleaned,
        "user_inputs": user_inputs,
        "status": "queued",
        "deleted": False,
        "created_at": utc_now_iso(),
        "updated_at": utc_now_iso(),
        "last_error": None,
        "research": {
            "status": "queued",
            "path": None,
            "error": None,
        },
        "variants": {
            "overview": _new_variant_state(enabled=overview),
            "deep_dive": _new_variant_state(enabled=deep_dive),
        },
    }


def update_topic(topic_id: str, updater) -> dict | None:
    """Apply ``updater`` to one topic and save it, serialized with other writers.

    Only the updated topic's ``updated_at`` changes. If ``updater`` raises, nothing is saved.
    The updater runs while the state lock is held, so it must not make network calls.
    """
    with _STATE_LOCK:
        state = load_state()
        for idx, topic in enumerate(state["topics"]):
            if topic["id"] == topic_id:
                topic_copy = deepcopy(topic)
                updater(topic_copy)
                topic_copy["updated_at"] = utc_now_iso()
                topic_copy = _normalize_topic(topic_copy)
                state["topics"][idx] = topic_copy
                save_state(state)
                return topic_copy
    return None


def retry_topic(topic_id: str) -> dict | None:
    def apply(topic: dict) -> None:
        topic["last_error"] = None
        research = topic.setdefault("research", {})

        if research.get("status") == "failed":
            research["status"] = "queued"
            research["path"] = None
            research["error"] = None
            for variant in topic["variants"].values():
                if not variant.get("enabled"):
                    variant["status"] = "disabled"
                    continue
                _retry_reset_variant_from_stage(variant, stage="script")
            topic["status"] = "queued"
            return

        did_targeted_reset = False
        for variant in topic["variants"].values():
            if not variant.get("enabled"):
                variant["status"] = "disabled"
                continue
            failed_stage = _retry_detect_failed_stage(variant)
            if failed_stage is None:
                continue
            _retry_reset_variant_from_stage(variant, stage=failed_stage)
            did_targeted_reset = True

        if not did_targeted_reset:
            research["status"] = "queued"
            research["path"] = None
            research["error"] = None
            for variant in topic["variants"].values():
                if not variant.get("enabled"):
                    variant["status"] = "disabled"
                    continue
                _retry_reset_variant_from_stage(variant, stage="script")

        topic["status"] = recompute_topic_status(topic)

    return update_topic(topic_id, apply)


def _retry_detect_failed_stage(variant: dict) -> str | None:
    script = variant.setdefault("script", {})
    audio = variant.setdefault("audio", {})
    publish = variant.setdefault("publish", {})

    if publish.get("status") == "failed" or publish.get("error"):
        return "publish"
    if audio.get("status") == "failed" or audio.get("error"):
        return "audio"
    if script.get("status") == "failed" or script.get("error"):
        return "script"
    if variant.get("status") == "failed":
        return "script"
    return None


def _retry_reset_variant_from_stage(variant: dict, *, stage: str) -> None:
    if stage == "publish":
        _retry_reset_publish(variant)
        variant["status"] = "generated"
        return

    if stage == "audio":
        _retry_reset_audio(variant)
        _retry_reset_publish(variant)
        variant["audio_path"] = None
        variant["status"] = "queued"
        return

    _retry_reset_script(variant)
    _retry_reset_audio(variant)
    _retry_reset_publish(variant)
    variant["script_path"] = None
    variant["audio_path"] = None
    variant["published_title"] = None
    variant["published_at"] = None
    variant["status"] = "queued"


def _retry_reset_script(variant: dict) -> None:
    script = variant.setdefault("script", {})
    script["status"] = "queued"
    script["path"] = None
    script["model"] = None
    script["error"] = None


def _retry_reset_audio(variant: dict) -> None:
    audio = variant.setdefault("audio", {})
    audio["status"] = "queued"
    audio["path"] = None
    audio["provider"] = None
    audio["voice"] = None
    audio["voice_id"] = None
    audio["model"] = None
    audio["segment_count"] = None
    audio["duration_seconds"] = None
    audio["error"] = None


def _retry_reset_publish(variant: dict) -> None:
    publish = variant.setdefault("publish", {})
    publish["status"] = "queued"
    publish["public_url"] = None
    publish["completed_at"] = None
    publish["error"] = None


def unpublish_topic(topic_id: str) -> dict | None:
    def apply(topic: dict) -> None:
        topic["deleted"] = True
        topic["status"] = "unpublished"

    return update_topic(topic_id, apply)


def request_publish(topic_id: str, variant_name: str) -> dict | None:
    """Ask the worker to publish a generated variant. Used when auto-publish is off."""

    def apply(topic: dict) -> None:
        variant = topic["variants"].get(variant_name)
        if not variant or not variant.get("enabled") or variant.get("status") != "generated":
            raise ValueError(f"Only a generated variant can be published: {variant_name}")
        variant["publish"].update(status="requested", error=None)

    return update_topic(topic_id, apply)


def recompute_topic_status(topic: dict) -> str:
    if (topic.get("research") or {}).get("status") == "failed":
        return "failed"
    variants = [variant for variant in topic.get("variants", {}).values() if variant.get("enabled")]
    if not variants:
        return topic.get("status", "queued")
    statuses = [variant.get("status") for variant in variants]
    if any(status == "failed" for status in statuses):
        return "failed"
    if all(status == "published" for status in statuses):
        return "published"
    if all(status in {"exported", "published"} for status in statuses):
        return "exported" if any(status == "exported" for status in statuses) else "published"
    if all(status in {"generated", "exported", "published"} for status in statuses):
        return "generated" if any(status == "generated" for status in statuses) else "processing"
    if any(status == "processing" for status in statuses) or (topic.get("research") or {}).get("status") == "processing":
        return "processing"
    if all(status == "queued" for status in statuses) and (topic.get("research") or {}).get("status") == "queued":
        return "queued"
    return topic.get("status", "queued")


def _normalize_topic(topic: dict) -> dict:
    topic = deepcopy(topic)
    topic["user_inputs"] = _normalize_user_inputs(topic.get("user_inputs"))
    topic.setdefault("episode_number", None)
    topic.setdefault("status", "queued")
    topic.setdefault("deleted", False)
    topic.setdefault("created_at", utc_now_iso())
    topic.setdefault("updated_at", topic["created_at"])
    topic.setdefault("last_error", None)
    topic["research"] = _normalize_research(topic.get("research"))
    topic.setdefault("variants", {})
    for variant_name in ("overview", "deep_dive"):
        topic["variants"][variant_name] = _normalize_variant(topic["variants"].get(variant_name))
    if topic["status"] not in {"failed", "processing", "unpublished"}:
        topic["status"] = recompute_topic_status(topic)
    return topic


def _normalize_topics(topics: list[dict]) -> list[dict]:
    normalized = [_normalize_topic(topic) for topic in topics]
    _assign_missing_episode_numbers(normalized)
    return normalized


def _assign_missing_episode_numbers(topics: list[dict]) -> None:
    used_numbers: set[int] = set()
    unresolved: list[dict] = []

    for topic in topics:
        explicit = _coerce_episode_number(topic.get("episode_number"))
        if explicit and explicit not in used_numbers:
            topic["episode_number"] = explicit
            used_numbers.add(explicit)
        else:
            topic["episode_number"] = None
            unresolved.append(topic)

    still_unresolved: list[dict] = []
    for topic in unresolved:
        inferred = next((value for value in _topic_episode_number_candidates(topic) if value not in used_numbers), None)
        if inferred is not None:
            topic["episode_number"] = inferred
            used_numbers.add(inferred)
        else:
            still_unresolved.append(topic)

    next_number = 1
    for topic in still_unresolved:
        while next_number in used_numbers:
            next_number += 1
        topic["episode_number"] = next_number
        used_numbers.add(next_number)
        next_number += 1


def _topic_episode_number(topic: dict) -> int:
    explicit = _coerce_episode_number(topic.get("episode_number"))
    if explicit is not None:
        return explicit
    candidates = _topic_episode_number_candidates(topic)
    if candidates:
        return candidates[0]
    return 1


def _coerce_episode_number(value) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _topic_episode_number_candidates(topic: dict) -> list[int]:
    candidates: list[int] = []

    def add_candidate(raw_value) -> None:
        number = _extract_episode_number(raw_value)
        if number is not None and number not in candidates:
            candidates.append(number)

    add_candidate((topic.get("research") or {}).get("path"))
    for variant in (topic.get("variants") or {}).values():
        add_candidate(variant.get("script_path"))
        add_candidate(variant.get("audio_path"))
        add_candidate((variant.get("script") or {}).get("path"))
        add_candidate((variant.get("audio") or {}).get("path"))
        add_candidate((variant.get("publish") or {}).get("public_url"))
    return candidates


def _extract_episode_number(raw_value) -> int | None:
    if not raw_value:
        return None
    match = EPISODE_NUMBER_RE.search(str(raw_value))
    if not match:
        return None
    return int(match.group(1))


def _normalize_user_inputs(user_inputs: dict | None) -> dict:
    normalized = deepcopy(user_inputs or {})
    # Topics created before instructions applied to research stored them as script_steering.
    legacy_steering = normalized.pop("script_steering", None)
    normalized["instructions"] = _normalize_instructions(normalized.get("instructions") or legacy_steering)
    # Topics created before framings existed have none and use the default framing.
    normalized["framing"] = str(normalized.get("framing") or "").strip()
    return normalized


def _normalize_instructions(raw_value) -> str:
    value = str(raw_value or "")
    value = re.sub(r"\s+", " ", value).strip()
    return value[:1000]


def _normalize_research(research: dict | None) -> dict:
    research = deepcopy(research or {})
    research.setdefault("status", "queued")
    research.setdefault("path", None)
    research.setdefault("error", None)
    return research


def _normalize_variant(variant: dict | None) -> dict:
    variant = deepcopy(variant or {})
    enabled = bool(variant.get("enabled", False))
    status = variant.get("status") or ("queued" if enabled else "disabled")
    script_path = variant.get("script_path") or ((variant.get("script") or {}).get("path"))
    audio_path = variant.get("audio_path") or ((variant.get("audio") or {}).get("path"))
    publish_info = deepcopy(variant.get("publish") or {})

    script = deepcopy(variant.get("script") or {})
    script.setdefault("status", _artifact_stage_status(status, enabled, script_path))
    script.setdefault("path", script_path)
    script.setdefault("model", None)
    script.setdefault("error", None)

    audio = deepcopy(variant.get("audio") or {})
    audio.setdefault("status", _artifact_stage_status(status, enabled, audio_path))
    audio.setdefault("path", audio_path)
    audio.setdefault("provider", None)
    if not audio.get("voice") and audio.get("voice_id"):
        audio["voice"] = audio.get("voice_id")
    if not audio.get("voice_id") and audio.get("voice"):
        audio["voice_id"] = audio.get("voice")
    audio.setdefault("voice", None)
    audio.setdefault("voice_id", None)
    audio.setdefault("model", None)
    audio.setdefault("segment_count", None)
    audio.setdefault("duration_seconds", None)
    audio.setdefault("error", None)

    publish_info.setdefault("status", _publish_stage_status(status, enabled, publish_info.get("public_url")))
    publish_info.setdefault("public_url", None)
    publish_info.setdefault("completed_at", variant.get("published_at"))
    publish_info.setdefault("error", None)

    normalized = {
        "enabled": enabled,
        "status": status,
        "script_path": script["path"],
        "audio_path": audio["path"],
        "published_title": variant.get("published_title"),
        "published_at": variant.get("published_at"),
        "script": script,
        "audio": audio,
        "publish": publish_info,
    }
    if not enabled:
        normalized["status"] = "disabled"
        normalized["script"]["status"] = "disabled"
        normalized["audio"]["status"] = "disabled"
        normalized["publish"]["status"] = "disabled"
    return normalized


def _artifact_stage_status(variant_status: str, enabled: bool, artifact_path: str | None) -> str:
    if not enabled:
        return "disabled"
    if artifact_path and variant_status in {"generated", "exported", "published"}:
        return "done"
    if variant_status == "failed":
        return "failed"
    if variant_status == "processing":
        return "processing"
    return "queued"


def _publish_stage_status(variant_status: str, enabled: bool, public_url: str | None) -> str:
    if not enabled:
        return "disabled"
    if public_url or variant_status in {"exported", "published"}:
        return "done"
    if variant_status == "failed":
        return "failed"
    if variant_status == "processing":
        return "processing"
    return "queued"


def _new_variant_state(*, enabled: bool) -> dict:
    status = "queued" if enabled else "disabled"
    return {
        "enabled": enabled,
        "status": status,
        "script_path": None,
        "audio_path": None,
        "published_title": None,
        "published_at": None,
        "script": {
            "status": status,
            "path": None,
            "model": None,
            "error": None,
        },
        "audio": {
            "status": status,
            "path": None,
            "provider": None,
            "voice": None,
            "voice_id": None,
            "model": None,
            "segment_count": None,
            "duration_seconds": None,
            "error": None,
        },
        "publish": {
            "status": status,
            "public_url": None,
            "completed_at": None,
            "error": None,
        },
    }
