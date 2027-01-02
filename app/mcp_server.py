"""MCP server that lets an agent queue topics and read generated artifacts. It runs inside the app process.

`scripts/run_app.py` serves it over Streamable HTTP on its own port (`POD_MCP_PORT`), next to the
Waitress web UI, because the MCP SDK's HTTP transport is ASGI. A submitted topic wakes the worker.
"""
from __future__ import annotations

from collections.abc import Callable
import functools
import threading
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field
import uvicorn

from .artifacts import (
    MAX_TOPICS_LIMIT,
    filter_topics,
    read_research_text,
    read_variant_script_text,
    topic_summary,
)
from .storage import EXTERNAL_REF_MAX_LENGTH, create_topic, get_topic as load_topic

Variant = Literal["overview", "deep_dive"]
ArtifactKind = Literal["research", "script"]

# The endpoint has no authentication, so accept only loopback Host and Origin headers. Set them
# explicitly: the SDK enables these checks only based on a host argument, and in Docker the app binds 0.0.0.0.
LOOPBACK_ONLY = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
    allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
)


class Period(BaseModel):
    start: Annotated[str, Field(description="First day the episode covers, YYYY-MM-DD.")]
    end: Annotated[str, Field(description="Last day the episode covers, YYYY-MM-DD. Not before start.")]


class SubmittedTopic(BaseModel):
    topic_id: str
    status: Annotated[str, Field(description="Status of the topic now. A repeated external_ref returns the existing topic as it is.")]


class ResearchSummary(BaseModel):
    status: str
    available: bool
    url: str | None = None


class ScriptSummary(BaseModel):
    status: str
    available: bool
    model: str | None = None
    url: str | None = None


class AudioSummary(BaseModel):
    status: str
    available: bool
    duration_seconds: float | None = None
    url: str | None = None


class PublishSummary(BaseModel):
    status: str
    public_url: str | None = None
    completed_at: str | None = None


class VariantSummary(BaseModel):
    enabled: bool
    status: str
    published_title: str | None = None
    audio_revision: int
    script: ScriptSummary
    audio: AudioSummary
    publish: PublishSummary


class TopicSummary(BaseModel):
    id: str
    episode_number: int
    episode_label: str
    prompt: str
    framing: str
    instructions: str
    period: Period | None = None
    external_ref: str | None = None
    status: str
    created_at: str
    updated_at: str
    research: ResearchSummary
    variants: dict[Variant, VariantSummary]


class TopicList(BaseModel):
    topics: list[TopicSummary]


class ArtifactContent(BaseModel):
    topic_id: str
    artifact: ArtifactKind
    variant: Variant | None = None
    content: str


def submit_topic(
    prompt: Annotated[str, Field(description="The episode topic, as typed into the web form.")],
    period: Annotated[Period, Field(description="Time window the episode covers. Rendered into the research and script prompts.")],
    variants: Annotated[list[Variant], Field(description="Episode variants to generate.")] = ["overview"],
    instructions: Annotated[str, Field(description="Optional extra instructions for research and script.")] = "",
    framing: Annotated[
        str,
        Field(description="Framing id from the app's framings.yaml, for example 'news'. Empty uses the default. An unknown id fails with the list of available ids."),
    ] = "",
    external_ref: Annotated[
        str,
        Field(description=f"Optional idempotency key, at most {EXTERNAL_REF_MAX_LENGTH} characters. Repeating it returns the existing topic and queues nothing."),
    ] = "",
) -> SubmittedTopic:
    """Queue a podcast episode topic. The app's worker starts on it right away.

    Fire and forget: the call returns once the topic is stored, not when the episode is ready.
    """
    if not period.start.strip() and not period.end.strip():
        raise ToolError("Period is required")
    try:
        topic = create_topic(
            prompt=prompt,
            overview="overview" in variants,
            deep_dive="deep_dive" in variants,
            instructions=instructions,
            framing=framing,
            period_start=period.start,
            period_end=period.end,
            external_ref=external_ref,
        )
    except ValueError as exc:
        # Only ToolError messages reach the client; other exceptions arrive as a generic error.
        raise ToolError(str(exc)) from exc
    return SubmittedTopic(topic_id=topic["id"], status=topic["status"])


def _require_active_topic(topic_id: str) -> dict:
    topic = load_topic(topic_id)
    if not topic or topic.get("deleted"):
        raise ToolError(f"Topic not found: {topic_id}")
    return topic


def list_topics(
    framing: Annotated[str, Field(description="Optional framing id filter, for example 'news'.")] = "",
    status: Annotated[str, Field(description="Optional topic status filter, for example 'published' or 'generated'.")] = "",
    external_ref: Annotated[str, Field(description="Optional exact external_ref filter.")] = "",
    limit: Annotated[int, Field(description=f"Maximum number of recent topics to return (1..{MAX_TOPICS_LIMIT}).")] = 20,
) -> TopicList:
    """List recent non-deleted topics with stage status and artifact availability."""
    try:
        topics = filter_topics(framing=framing, status=status, external_ref=external_ref, limit=limit)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return TopicList(topics=[TopicSummary.model_validate(topic_summary(topic)) for topic in topics])


def get_topic(
    topic_id: Annotated[str, Field(description="The topic id to inspect.")],
) -> TopicSummary:
    """Fetch metadata, stage status, and artifact availability for one topic."""
    return TopicSummary.model_validate(topic_summary(_require_active_topic(topic_id)))


def get_artifact(
    topic_id: Annotated[str, Field(description="The topic id that owns the artifact.")],
    artifact: Annotated[ArtifactKind, Field(description="Which artifact to read: 'research' or 'script'.")],
    variant: Annotated[Variant | None, Field(description="Required when artifact is 'script': 'overview' or 'deep_dive'.")] = None,
) -> ArtifactContent:
    """Read the generated research notes or variant script markdown for a topic."""
    topic = _require_active_topic(topic_id)
    if artifact == "research":
        content = read_research_text(topic)
        if content is None:
            raise ToolError("Research artifact is not available")
        return ArtifactContent(topic_id=topic_id, artifact="research", content=content)

    if variant is None:
        raise ToolError("variant is required when artifact is 'script'")
    content = read_variant_script_text(topic, variant)
    if content is None:
        raise ToolError(f"Script artifact for '{variant}' is not available")
    return ArtifactContent(topic_id=topic_id, artifact="script", variant=variant, content=content)


def build_server(wake_worker: Callable[[], None]) -> MCPServer:
    server = MCPServer(
        name="prompting-for-competence",
        instructions="Queues podcast episode topics and reads prior topic metadata and research/script artifacts for the Prompting for Competence app.",
    )

    @functools.wraps(submit_topic)
    def submit_and_wake(*args, **kwargs) -> SubmittedTopic:
        result = submit_topic(*args, **kwargs)
        wake_worker()
        return result

    server.tool()(submit_and_wake)
    server.tool()(list_topics)
    server.tool()(get_topic)
    server.tool()(get_artifact)
    return server


def start_http_server(wake_worker: Callable[[], None], *, host: str, port: int) -> uvicorn.Server:
    """Serve the MCP endpoint at /mcp on a daemon thread. Set `should_exit` on the result to stop it."""
    # Stateless, so an app restart doesn't leave the agent holding a dead session id.
    asgi_app = build_server(wake_worker).streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=LOOPBACK_ONLY,
    )
    server = uvicorn.Server(uvicorn.Config(asgi_app, host=host, port=port, log_level="warning"))
    threading.Thread(target=server.run, name="pod-mcp", daemon=True).start()
    return server
