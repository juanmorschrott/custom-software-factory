"""Tracker tools for agents, as an in-process MCP server.

Built on the TrackerAdapter, so they work the same for Linear or Jira.
Read-only on purpose: agents propose, the orchestrator decides and writes.
"""

from __future__ import annotations

import json
from typing import Any

from claude_agent_sdk import McpSdkServerConfig, SdkMcpTool, create_sdk_mcp_server, tool

from factory.trackers.base import TrackerAdapter

SERVER_NAME = "tracker"


def _text(payload: object) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(payload, default=str, indent=2)}]}


def tracker_tools(tracker: TrackerAdapter) -> list[SdkMcpTool[Any]]:
    """Read-only tools over `tracker`."""

    @tool(
        "list_factory_tickets",
        "List the open tickets in the factory (id, title, state). "
        "Use it to spot duplicates or related work.",
        {},
    )
    async def list_factory_tickets(_args: dict[str, Any]) -> dict[str, Any]:
        tickets = await tracker.poll()
        return _text([{"id": t.id, "title": t.title, "state": t.state} for t in tickets])

    @tool(
        "get_ticket",
        "Read a ticket's full title, description, labels and state.",
        {"ticket_id": str},
    )
    async def get_ticket(args: dict[str, Any]) -> dict[str, Any]:
        ticket = await tracker.get(args["ticket_id"])
        return _text(ticket.model_dump(mode="json"))

    @tool("list_comments", "Read a ticket's comments, oldest first.", {"ticket_id": str})
    async def list_comments(args: dict[str, Any]) -> dict[str, Any]:
        comments = await tracker.comments(args["ticket_id"])
        return _text([c.model_dump(mode="json") for c in comments])

    return [list_factory_tickets, get_ticket, list_comments]


def tracker_server(tracker: TrackerAdapter) -> tuple[McpSdkServerConfig, list[str]]:
    """Return the MCP server config and the fully-qualified tool names to allow."""
    tools = tracker_tools(tracker)
    server = create_sdk_mcp_server(name=SERVER_NAME, tools=tools)
    return server, [f"mcp__{SERVER_NAME}__{t.name}" for t in tools]
