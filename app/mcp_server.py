"""MCP server that lets an agent queue topics in the app's database.

It runs as its own stdio process inside the app's container and only inserts topics. The app's
worker picks them up on its next poll, because its wake event does not reach other processes.
"""
from __future__ import annotations

from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from .framings import load_framings
from .storage import EXTERNAL_REF_MAX_LENGTH, check_db, create_topic

Variant = Literal["overview", "deep_dive"]


class Period(BaseModel):
    start: Annotated[str, Field(description="First day the episode covers, YYYY-MM-DD.")]
    end: Annotated[str, Field(description="Last day the episode covers, YYYY-MM-DD. Not before start.")]


class SubmittedTopic(BaseModel):
    topic_id: str
    status: Annotated[str, Field(description="Status of the topic now. A repeated external_ref returns the existing topic as it is.")]


def check_ready() -> None:
    """Fail before serving when the database or framing catalog can't be used."""
    check_db()
    load_framings()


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
    """Queue a podcast episode topic. The app's worker starts it on its next poll.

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


def build_server() -> MCPServer:
    server = MCPServer(
        name="prompting-for-competence",
        instructions="Queues podcast episode topics for the Prompting for Competence app.",
    )
    server.tool()(submit_topic)
    return server
