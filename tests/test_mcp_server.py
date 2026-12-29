import asyncio
import json
import socket
import threading
import time
import urllib.error
import urllib.request

from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError
import pytest
import uvicorn

from app import mcp_server, storage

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


def test_registered_tool_wakes_the_worker_only_after_storing_a_topic():
    wakes = []
    [tool] = mcp_server.build_server(lambda: wakes.append(True))._tool_manager.list_tools()
    assert tool.name == "submit_topic"

    result = tool.fn(prompt="AI news", period=mcp_server.Period(**WEEK))
    assert storage.get_topic(result.topic_id)["status"] == "queued"
    assert wakes == [True]

    with pytest.raises(ToolError):
        tool.fn(prompt=" ", period=mcp_server.Period(**WEEK))
    assert wakes == [True]


def test_http_server_runs_uvicorn_on_a_daemon_thread(monkeypatch):
    ran = []
    started = threading.Event()

    def run(server):
        ran.append((server, threading.current_thread()))
        started.set()

    monkeypatch.setattr(uvicorn.Server, "run", run)
    server = mcp_server.start_http_server(lambda: None, host="0.0.0.0", port=4331)
    assert started.wait(timeout=5)
    [(ran_server, thread)] = ran
    assert ran_server is server
    assert (thread.name, thread.daemon) == ("pod-mcp", True)
    assert (server.config.host, server.config.port) == ("0.0.0.0", 4331)


def post_status(url: str, headers: dict) -> int:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream", **headers,
    })
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


@pytest.mark.integration
def test_http_endpoint_queues_topics_wakes_the_worker_and_rejects_foreign_hosts():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    wakes = []
    server = mcp_server.start_http_server(lambda: wakes.append(True), host="127.0.0.1", port=port)
    url = f"http://127.0.0.1:{port}/mcp"

    async def session():
        async with Client(url) as client:
            tools = await client.list_tools()
            queued = await client.call_tool("submit_topic", {"prompt": "AI news", "period": WEEK, "external_ref": "w50"})
            repeated = await client.call_tool("submit_topic", {"prompt": "AI news", "period": WEEK, "external_ref": "w50"})
            invalid = await client.call_tool("submit_topic", {"prompt": "AI news", "period": {"start": "2026-12-13", "end": "2026-12-07"}})
            no_period = await client.call_tool("submit_topic", {"prompt": "AI news"})
            return tools, queued, repeated, invalid, no_period

    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "MCP server did not start"
            time.sleep(0.05)
        tools, queued, repeated, invalid, no_period = asyncio.run(session())
        foreign_host = post_status(url, {"Host": "attacker.example"})
        foreign_origin = post_status(url, {"Origin": "http://attacker.example"})
    finally:
        server.should_exit = True
        for thread in threading.enumerate():
            if thread.name == "pod-mcp":
                thread.join(timeout=10)

    [tool] = tools.tools
    assert tool.name == "submit_topic"
    assert tool.input_schema["required"] == ["prompt", "period"]
    assert queued.is_error is False
    assert queued.structured_content["status"] == "queued"
    assert repeated.structured_content == queued.structured_content
    assert storage.get_topic(queued.structured_content["topic_id"])["period"] == WEEK
    assert invalid.is_error is True
    assert "Period end must not be before its start" in invalid.content[0].text
    assert no_period.is_error is True
    assert "period" in no_period.content[0].text
    assert len(storage.list_topics()) == 1
    assert wakes == [True, True]
    assert (foreign_host, foreign_origin) == (421, 403)