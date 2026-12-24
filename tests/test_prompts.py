from pathlib import Path

import pytest


def test_prompts_ship_with_the_app_and_ignored_runtime_copies_are_logged(tmp_path, monkeypatch, caplog):
    runtime_dir = tmp_path / "runtime"
    (runtime_dir / "config" / "prompts").mkdir(parents=True)
    (runtime_dir / "config" / "prompts" / "research_prompt.txt").write_text("stale copy {topic_prompt}", encoding="utf-8")
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    import importlib
    import app.config as config

    importlib.reload(config)
    with caplog.at_level("WARNING"):
        config.ensure_runtime_dirs()

    assert config.PROMPTS_DIR == config.DEFAULT_PROMPTS_DIR.resolve()
    assert config.RESEARCH_PROMPT_PATH == config.DEFAULT_PROMPTS_DIR.resolve() / "research_prompt.txt"
    assert "Ignoring prompt files in" in caplog.text

    monkeypatch.setenv("POD_PROMPTS_DIR", str(runtime_dir / "config" / "prompts"))
    importlib.reload(config)
    caplog.clear()
    with caplog.at_level("WARNING"):
        config.ensure_runtime_dirs()

    assert config.RESEARCH_PROMPT_PATH == (runtime_dir / "config" / "prompts" / "research_prompt.txt").resolve()
    assert "Ignoring prompt files in" not in caplog.text


def test_shared_prompt_values_include_listener_and_instructions():
    from app.prompt_loader import shared_prompt_values

    empty = shared_prompt_values({"prompt": " MCP "})
    steered = shared_prompt_values({"prompt": "MCP", "user_inputs": {"instructions": "Focus on the EU."}})

    assert empty["topic_prompt"] == "MCP"
    assert "Never mention or address the listener's role" in empty["listener_profile"]
    assert empty["instructions_block"] == "Additional instructions from the listener: none"
    assert steered["instructions_block"] == "Additional instructions from the listener:\nFocus on the EU."
    assert empty["framing_label"] == "Software engineering"


def test_shared_prompt_values_render_the_topic_date_into_the_news_framing():
    from app.prompt_loader import shared_prompt_values

    values = shared_prompt_values(
        {"prompt": "AI news", "created_at": "2026-06-15T12:00:00+00:00", "user_inputs": {"framing": "news"}}
    )

    assert values["framing_label"] == "News report"
    assert values["topic_date"] == "2026-06-15"
    assert "14 days up to 2026-06-15" in values["framing_research"]
    assert "news briefing as of 2026-06-15" in values["framing_script"]


def test_unknown_framing_fails_with_the_available_ids():
    from app.prompt_loader import shared_prompt_values

    with pytest.raises(ValueError, match="Unknown framing 'retired'. Available framings: software_engineering, general, news"):
        shared_prompt_values({"prompt": "MCP", "user_inputs": {"framing": "retired"}})


def test_topic_date_falls_back_to_the_raw_value_when_it_is_not_iso():
    from app.storage import topic_date

    assert topic_date({"created_at": "sometime in June"}) == "sometime i"
    assert topic_date({}) == ""


@pytest.mark.parametrize("framing", ["software_engineering", "general", "news"])
def test_shipped_prompts_render_with_shared_values(framing):
    from app import config
    from app.prompt_loader import load_prompt_template, render_prompt_template, shared_prompt_values

    topic = {"prompt": "MCP", "created_at": "2026-06-15T12:00:00+00:00",
             "user_inputs": {"instructions": "Focus on the EU.", "framing": framing}}
    values = {
        **shared_prompt_values(topic),
        "variant_label": "overview",
        "target_minutes": 5,
        "script_title": "MCP",
        "research_markdown": "notes",
    }
    for path in (config.RESEARCH_PROMPT_PATH, config.SCRIPT_OVERVIEW_PROMPT_PATH, config.SCRIPT_DEEP_DIVE_PROMPT_PATH):
        rendered = render_prompt_template(load_prompt_template(path), values)
        assert "Focus on the EU." in rendered
        assert "Never mention or address the listener's role" in rendered
        assert f"LENS: {values['framing_label']}" in rendered
        assert "senior systems architect" not in rendered

    research_prompt = load_prompt_template(config.RESEARCH_PROMPT_PATH)
    from app.research import REQUIRED_HEADINGS

    assert all(heading in research_prompt for heading in REQUIRED_HEADINGS)


VALID_FRAMING = "  - id: plain\n    label: Plain\n    default: true\n    research: r\n    script: s\n"


@pytest.mark.parametrize(
    "catalog,error",
    [
        (None, "Framing catalog is missing"),
        ("framings: []\n", "must define a non-empty 'framings' list"),
        ("- just a list\n", "must define a non-empty 'framings' list"),
        ("framings:\n  - plain\n", "Framing #1 .* must be a mapping"),
        ("framings:\n  - id: Not Valid\n", "Framing #1 .* needs an id"),
        ("framings:\n  - id: plain\n    label: Plain\n    research: r\n", "Framing 'plain' .* needs a non-empty 'script'"),
        ("framings:\n" + VALID_FRAMING + VALID_FRAMING, "repeats the id 'plain'"),
        ("framings:\n" + VALID_FRAMING.replace("true", "false"), r"exactly one framing as default \(found 0\)"),
    ],
)
def test_framing_catalog_rejects_invalid_files(tmp_path, catalog, error):
    from app.framings import load_framings

    path = tmp_path / "framings.yaml"
    if catalog is not None:
        path.write_text(catalog, encoding="utf-8")

    with pytest.raises(RuntimeError, match=error):
        load_framings(path)


def test_prompt_loader_reads_and_renders_templates(tmp_path):
    from app.prompt_loader import load_prompt_template, render_prompt_template

    prompt_path = tmp_path / "prompt.txt"
    prompt_path.write_text("Hello {name} from {place}", encoding="utf-8")

    template = load_prompt_template(prompt_path)
    rendered = render_prompt_template(template, {"name": "Petr", "place": "Azure"})

    assert rendered == "Hello Petr from Azure"


def test_prompt_loader_rejects_missing_and_empty_templates(tmp_path):
    from app.prompt_loader import load_prompt_template

    missing_path = tmp_path / "missing.txt"
    try:
        load_prompt_template(missing_path)
        assert False, "expected missing prompt file to raise"
    except RuntimeError as exc:
        assert str(missing_path) in str(exc)

    empty_path = tmp_path / "empty.txt"
    empty_path.write_text("\n", encoding="utf-8")
    try:
        load_prompt_template(empty_path)
        assert False, "expected empty prompt file to raise"
    except RuntimeError as exc:
        assert str(empty_path) in str(exc)


def test_prompt_loader_rejects_missing_placeholders():
    from app.prompt_loader import render_prompt_template

    try:
        render_prompt_template("Hello {name}", {"place": "Azure"})
        assert False, "expected missing placeholder to raise"
    except RuntimeError as exc:
        assert "name" in str(exc)


def test_shared_prompt_values_render_the_period_as_a_time_window():
    from app.prompt_loader import shared_prompt_values

    window = {"start": "2026-12-09", "end": "2026-12-16"}

    assert shared_prompt_values({"prompt": "MCP"})["period_block"] == ""
    assert shared_prompt_values({"prompt": "MCP", "period": None})["period_block"] == ""
    assert shared_prompt_values({"prompt": "MCP", "period": window})["period_block"] == (
        "Cover developments from 2026-12-09 to 2026-12-16."
    )
