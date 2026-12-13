from __future__ import annotations

from pathlib import Path
from string import Formatter

from .config import LISTENER_PROFILE_PROMPT_PATH


def shared_prompt_values(topic: dict) -> dict[str, str]:
    """Placeholder values every stage prompt can use: the topic, the listener, and the user's instructions."""
    return {
        "topic_prompt": str(topic["prompt"]).strip(),
        "listener_profile": load_prompt_template(LISTENER_PROFILE_PROMPT_PATH).strip(),
        "instructions_block": _instructions_block(topic),
    }


def _instructions_block(topic: dict) -> str:
    instructions = str((topic.get("user_inputs") or {}).get("instructions") or "").strip()
    if not instructions:
        return "Additional instructions from the listener: none"
    return f"Additional instructions from the listener:\n{instructions}"


def load_prompt_template(path: Path) -> str:
    if not path.exists():
        raise RuntimeError(f"Prompt template file is missing: {path}")
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise RuntimeError(f"Prompt template file is empty: {path}")
    return text


def render_prompt_template(template: str, values: dict[str, object]) -> str:
    required_names = {
        field_name
        for _, field_name, _, _ in Formatter().parse(template)
        if field_name
    }
    missing_names = sorted(name for name in required_names if name not in values)
    if missing_names:
        raise RuntimeError(f"Prompt template is missing values for placeholders: {', '.join(missing_names)}")
    try:
        return template.format(**values)
    except KeyError as exc:
        raise RuntimeError(f"Prompt template is missing value for placeholder: {exc.args[0]}") from exc
