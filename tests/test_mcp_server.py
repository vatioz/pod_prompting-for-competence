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

from app import config, mcp_server, storage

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
    tools = {tool.name: tool for tool in mcp_server.build_server(lambda: wakes.append(True))._tool_manager.list_tools()}
    assert list(tools) == ["submit_topic", "list_topics", "get_topic", "get_artifact"]

    result = tools["submit_topic"].fn(prompt="AI news", period=mcp_server.Period(**WEEK))
    assert storage.get_topic(result.topic_id)["status"] == "queued"
    assert wakes == [True]

    with pytest.raises(ToolError):
        tools["submit_topic"].fn(prompt=" ", period=mcp_server.Period(**WEEK))
    assert wakes == [True]

    listed = tools["list_topics"].fn(limit=5)
    assert [topic.id for topic in listed.topics] == [result.topic_id]
    assert tools["get_topic"].fn(topic_id=result.topic_id).prompt == "AI news"
    assert wakes == [True]


def _seed_topic_artifacts(topic_id: str, *, research_text: str = "# Research\nFacts.", script_text: str = "# Script\nHello.") -> dict:
    config.ensure_runtime_dirs()
    topic = storage.get_topic(topic_id)
    research_path = config.GENERATED_RESEARCH_DIR / f"{storage.topic_artifact_stem(topic)}.md"
    script_path = config.GENERATED_SCRIPTS_DIR / f"{storage.topic_artifact_stem(topic, 'overview')}.md"
    research_path.write_text(research_text, encoding="utf-8")
    script_path.write_text(script_text, encoding="utf-8")

    def apply(item: dict) -> None:
        item["research"].update(status="done", path=str(research_path), error=None)
        item["variants"]["overview"]["script_path"] = str(script_path)
        item["variants"]["overview"]["script"].update(status="done", path=str(script_path), model="gpt-test", error=None)
        item["variants"]["overview"]["status"] = "generated"
        item["status"] = "generated"

    return storage.update_topic(topic_id, apply)


def test_read_tools_list_inspect_and_fetch_artifacts_with_validation():
    news = submit(prompt="AI weekly", framing="news", external_ref="news-w50")
    se = submit(prompt="SQLite internals", framing="software_engineering")
    _seed_topic_artifacts(news.topic_id, research_text="# News Research\nItem A.", script_text="# News Script\nIntro.")

    filtered = mcp_server.list_topics(framing="news", status="generated", external_ref="news-w50", limit=10)
    assert [item.id for item in filtered.topics] == [news.topic_id]
    assert filtered.topics[0].research.available is True
    assert filtered.topics[0].variants["overview"].script.available is True

    detail = mcp_server.get_topic(news.topic_id)
    assert detail.prompt == "AI weekly"
    assert detail.framing == "news"

    research = mcp_server.get_artifact(news.topic_id, "research")
    assert research.content == "# News Research\nItem A."
    assert research.variant is None

    script = mcp_server.get_artifact(news.topic_id, "script", variant="overview")
    assert script.content == "# News Script\nIntro."
    assert script.variant == "overview"

    with pytest.raises(ToolError, match="between 1 and"):
        mcp_server.list_topics(limit=0)
    with pytest.raises(ToolError, match="Unknown framing"):
        mcp_server.list_topics(framing="poetry")
    with pytest.raises(ToolError, match="Topic not found"):
        mcp_server.get_topic("missing")
    with pytest.raises(ToolError, match="Research artifact is not available"):
        mcp_server.get_artifact(se.topic_id, "research")
    with pytest.raises(ToolError, match="variant is required"):
        mcp_server.get_artifact(news.topic_id, "script")
    with pytest.raises(ToolError, match="Script artifact for 'deep_dive' is not available"):
        mcp_server.get_artifact(news.topic_id, "script", variant="deep_dive")

    storage.unpublish_topic(se.topic_id)
    with pytest.raises(ToolError, match="Topic not found"):
        mcp_server.get_topic(se.topic_id)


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
            topic_id = queued.structured_content["topic_id"]
            _seed_topic_artifacts(topic_id, research_text="# HTTP Research\nDetails.", script_text="# HTTP Script\nLines.")
            listed = await client.call_tool("list_topics", {"external_ref": "w50"})
            fetched = await client.call_tool("get_topic", {"topic_id": topic_id})
            research = await client.call_tool("get_artifact", {"topic_id": topic_id, "artifact": "research"})
            script = await client.call_tool("get_artifact", {"topic_id": topic_id, "artifact": "script", "variant": "overview"})
            return tools, queued, repeated, invalid, no_period, listed, fetched, research, script

    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "MCP server did not start"
            time.sleep(0.05)
        tools, queued, repeated, invalid, no_period, listed, fetched, research, script = asyncio.run(session())
        foreign_host = post_status(url, {"Host": "attacker.example"})
        foreign_origin = post_status(url, {"Origin": "http://attacker.example"})
    finally:
        server.should_exit = True
        for thread in threading.enumerate():
            if thread.name == "pod-mcp":
                thread.join(timeout=10)

    assert [tool.name for tool in tools.tools] == ["submit_topic", "list_topics", "get_topic", "get_artifact"]
    assert tools.tools[0].input_schema["required"] == ["prompt", "period"]
    assert queued.is_error is False
    assert queued.structured_content["status"] == "queued"
    assert repeated.structured_content == queued.structured_content
    assert storage.get_topic(queued.structured_content["topic_id"])["period"] == WEEK
    assert invalid.is_error is True
    assert "Period end must not be before its start" in invalid.content[0].text
    assert no_period.is_error is True
    assert "period" in no_period.content[0].text
    assert [item["id"] for item in listed.structured_content["topics"]] == [queued.structured_content["topic_id"]]
    assert fetched.structured_content["research"]["available"] is True
    assert research.structured_content["content"] == "# HTTP Research\nDetails."
    assert script.structured_content["content"] == "# HTTP Script\nLines."
    assert len(storage.list_topics()) == 1
    assert wakes == [True, True]
    assert (foreign_host, foreign_origin) == (421, 403)