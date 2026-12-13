from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .config import FRAMINGS_PATH

_ID_RE = re.compile(r"^[a-z0-9_]+$")
_TEXT_FIELDS = ("label", "research", "script")


@dataclass(frozen=True)
class Framing:
    id: str
    label: str
    research: str
    script: str
    dated_titles: bool = False


@dataclass(frozen=True)
class FramingCatalog:
    framings: tuple[Framing, ...]
    default: Framing

    def get(self, framing_id: str | None) -> Framing:
        """Return the framing with this id; an empty id means the default."""
        if not framing_id:
            return self.default
        for framing in self.framings:
            if framing.id == framing_id:
                return framing
        available = ", ".join(framing.id for framing in self.framings)
        raise ValueError(f"Unknown framing '{framing_id}'. Available framings: {available}")

    def for_topic(self, topic: dict) -> Framing:
        return self.get((topic.get("user_inputs") or {}).get("framing"))

    def label_for(self, topic: dict) -> str:
        """Display label that never fails, so the UI and feed survive a removed framing."""
        try:
            return self.for_topic(topic).label
        except ValueError:
            return str((topic.get("user_inputs") or {}).get("framing"))


def load_framings(path: Path | None = None) -> FramingCatalog:
    path = path or FRAMINGS_PATH
    if not path.exists():
        raise RuntimeError(f"Framing catalog is missing: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entries = data.get("framings") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise RuntimeError(f"Framing catalog {path} must define a non-empty 'framings' list")

    framings = []
    defaults = []
    for index, entry in enumerate(entries):
        framing = _parse_framing(entry, path, index)
        if any(existing.id == framing.id for existing in framings):
            raise RuntimeError(f"Framing catalog {path} repeats the id '{framing.id}'")
        framings.append(framing)
        if entry.get("default") is True:
            defaults.append(framing)
    if len(defaults) != 1:
        raise RuntimeError(f"Framing catalog {path} must mark exactly one framing as default (found {len(defaults)})")
    return FramingCatalog(framings=tuple(framings), default=defaults[0])


def _parse_framing(entry, path: Path, index: int) -> Framing:
    if not isinstance(entry, dict):
        raise RuntimeError(f"Framing #{index + 1} in {path} must be a mapping")
    framing_id = str(entry.get("id") or "").strip()
    if not _ID_RE.match(framing_id):
        raise RuntimeError(f"Framing #{index + 1} in {path} needs an id of lowercase letters, digits, or underscores")
    values = {}
    for field in _TEXT_FIELDS:
        value = entry.get(field)
        if not isinstance(value, str) or not value.strip():
            raise RuntimeError(f"Framing '{framing_id}' in {path} needs a non-empty '{field}'")
        values[field] = value.strip()
    return Framing(id=framing_id, dated_titles=entry.get("dated_titles") is True, **values)
