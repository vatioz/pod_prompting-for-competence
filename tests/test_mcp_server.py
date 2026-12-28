import asyncio
import os
from pathlib import Path
import runpy
import sqlite3
import sys

from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
import pytest

from app import mcp_server, storage

ROOT = Path(__file__).resolve().parent.parent
WEEK = {"start": "2026-12-07", "end": "2026-12-13"}


def submit(**arguments) -> mcp_server.SubmittedTopic:
    arguments["period"] = mcp_server.Period(**arguments.get("period", WEEK))
    return mcp_server.submit_topic(**arguments)


def test_submit_topic_queues_a_topic_with_all_arguments():
    result = submit(
        prompt="  AI agents news  ",
        variants=["overview", "deep_dive"],
        instructions="Skip funding rounds",
        framing="news",
        external_ref="weekly-ai-2026-W50",
    )

    topic = storage.get_topic(result.topic_id)
    assert result.status == "queued"
    assert topic["prompt"] == "AI agents news"
    assert topic["period"] == WEEK
    assert topic["user_inputs"] == {"instructions": "Skip funding rounds", "framing": "news"}
    assert topic["external_ref"] == "weekly-ai-2026-W50"
    assert topic["variants"]["overview"]["enabled"] and topic["variants"]["deep_dive"]["enabled"]


def test_submit_topic_defaults_to_overview_and_default_framing():
    topic = storage.get_topic(submit(prompt="SQLite WAL").topic_id)
    assert topic["variants"]["overview"]["enabled"] is True
    assert topic["variants"]["deep_dive"]["enabled"] is False
    assert topic["user_inputs"]["framing"] == "software_engineering"
    assert topic["external_ref"] is None


def test_repeated_external_ref_returns_the_existing_topic_without_queueing():
    first = submit(prompt="AI news", external_ref="w50")
    storage.update_topic(first.topic_id, lambda topic: topic.update(status="failed"))
    again = submit(prompt="AI news again", external_ref="w50")
    assert (again.topic_id, again.status) == (first.topic_id, "failed")
    assert len(storage.list_topics()) == 1


@pytest.mark.parametrize("arguments,message", [
    ({"period": {"start": "", "end": " "}}, "Period is required"),
    ({"period": {"start": "2026-12-07", "end": ""}}, "Period needs both a start and an end date"),
    ({"period": {"start": "07.12.2026", "end": "2026-12-13"}}, "YYYY-MM-DD"),
    ({"period": {"start": "2026-12-13", "end": "2026-12-07"}}, "Period end must not be before its start"),
    ({"prompt": " "}, "Prompt is required"),
    ({"variants": []}, "Select at least one episode variant"),
    ({"framing": "poetry"}, "Unknown framing 'poetry'"),
    ({"external_ref": "r" * 201}, "at most 200 characters"),
])
def test_invalid_arguments_return_the_validation_message_and_queue_nothing(arguments, message):
    with pytest.raises(ToolError, match=message):
        submit(**{"prompt": "x", **arguments})
    assert storage.list_topics() == []


def run_entrypoint(monkeypatch, *, root_in_path=True):
    runs = []
    monkeypatch.setattr(MCPServer, "run", lambda server, transport: runs.append((server, transport)))
    paths = [path for path in sys.path if path != str(ROOT)]
    monkeypatch.setattr(sys, "path", [str(ROOT), *paths] if root_in_path else paths)
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(str(ROOT / "scripts" / "run_mcp.py"), run_name="__main__")
    assert str(ROOT) in sys.path
    return exit_info.value.code, runs


@pytest.mark.parametrize("root_in_path", [True, False])
def test_entrypoint_serves_the_submit_tool_over_stdio(monkeypatch, capsys, root_in_path):
    code, runs = run_entrypoint(monkeypatch, root_in_path=root_in_path)
    assert code == 0
    [(server, transport)] = runs
    assert transport == "stdio"
    assert [tool.name for tool in server._tool_manager.list_tools()] == ["submit_topic"]
    assert capsys.readouterr().out == ""


def test_entrypoint_refuses_a_missing_database_without_creating_it(monkeypatch, capsys):
    for suffix in ("", "-wal", "-shm"):
        Path(f"{storage.DB_PATH}{suffix}").unlink(missing_ok=True)
    code, runs = run_entrypoint(monkeypatch)
    assert (code, runs) == (1, [])
    output = capsys.readouterr()
    assert output.out == ""
    assert "is missing. Start the app first" in output.err
    assert not storage.DB_PATH.exists()


def test_entrypoint_refuses_a_database_at_another_schema_version(monkeypatch, capsys):
    conn = sqlite3.connect(storage.DB_PATH)
    conn.execute("PRAGMA user_version = 1")
    conn.close()
    code, runs = run_entrypoint(monkeypatch)
    assert (code, runs) == (1, [])
    assert f"schema version 1, expected {storage.SCHEMA_VERSION}" in capsys.readouterr().err
    conn = sqlite3.connect(storage.DB_PATH)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    conn.close()


def test_entrypoint_refuses_a_broken_framing_catalog(monkeypatch, capsys, tmp_path):
    from app import framings

    broken = tmp_path / "framings.yaml"
    broken.write_text("framings: []\n", encoding="utf-8")
    monkeypatch.setattr(framings, "FRAMINGS_PATH", broken)
    code, runs = run_entrypoint(monkeypatch)
    assert (code, runs) == (1, [])
    assert capsys.readouterr().err.startswith("[mcp] ")


@pytest.mark.integration
def test_stdio_server_queues_topics_and_reports_validation_errors():
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(ROOT / "scripts" / "run_mcp.py")],
        env={"POD_RUNTIME_DIR": os.environ["POD_RUNTIME_DIR"]},
    )

    async def session():
        async with Client(params) as client:
            tools = await client.list_tools()
            queued = await client.call_tool("submit_topic", {"prompt": "AI news", "period": WEEK, "external_ref": "w50"})
            repeated = await client.call_tool("submit_topic", {"prompt": "AI news", "period": WEEK, "external_ref": "w50"})
            invalid = await client.call_tool("submit_topic", {"prompt": "AI news", "period": {"start": "2026-12-13", "end": "2026-12-07"}})
            no_period = await client.call_tool("submit_topic", {"prompt": "AI news"})
            return tools, queued, repeated, invalid, no_period

    tools, queued, repeated, invalid, no_period = asyncio.run(session())
    [tool] = tools.tools
    assert tool.name == "submit_topic"
    assert tool.input_schema["required"] == ["prompt", "period"]
    assert queued.is_error is False
    assert repeated.structured_content == queued.structured_content
    assert queued.structured_content["status"] == "queued"
    assert storage.get_topic(queued.structured_content["topic_id"])["period"] == WEEK
    assert invalid.is_error is True
    assert "Period end must not be before its start" in invalid.content[0].text
    assert no_period.is_error is True
    assert "period" in no_period.content[0].text
    assert len(storage.list_topics()) == 1
