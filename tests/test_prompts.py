from pathlib import Path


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


def test_shipped_prompts_render_with_shared_values():
    from app import config
    from app.prompt_loader import load_prompt_template, render_prompt_template, shared_prompt_values

    values = {
        **shared_prompt_values({"prompt": "MCP", "user_inputs": {"instructions": "Focus on the EU."}}),
        "variant_label": "overview",
        "target_minutes": 5,
        "script_title": "MCP",
        "research_markdown": "notes",
    }
    for path in (config.RESEARCH_PROMPT_PATH, config.SCRIPT_OVERVIEW_PROMPT_PATH, config.SCRIPT_DEEP_DIVE_PROMPT_PATH):
        rendered = render_prompt_template(load_prompt_template(path), values)
        assert "Focus on the EU." in rendered
        assert "Never mention or address the listener's role" in rendered
        assert "senior systems architect" not in rendered

    research_prompt = load_prompt_template(config.RESEARCH_PROMPT_PATH)
    from app.research import REQUIRED_HEADINGS

    assert all(heading in research_prompt for heading in REQUIRED_HEADINGS)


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
