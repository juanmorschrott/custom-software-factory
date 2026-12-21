"""Triage agent: turns a raw ticket into a spec, or asks what is missing."""

from __future__ import annotations

import json
from typing import Literal

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query
from pydantic import BaseModel, Field

from factory.config import AgentConfig
from factory.models import Comment, Ticket
from factory.store import AgentRun
from factory.tools.tracker_tools import tracker_server
from factory.trackers.base import TrackerAdapter

SYSTEM_PROMPT = """\
You are the triage engineer of an AI software factory. The product is a modular
monorepo: a React + TypeScript web app (apps/web) and a Python FastAPI API (apps/api).

For the ticket you are given, decide one of:
- "implement": the request is clear and worth building. Write a short, concrete
  spec and testable acceptance criteria an implementer agent can follow.
- "needs_info": something essential is ambiguous or missing. Ask at most 3
  precise questions; do not guess.
- "reject": it is a duplicate, out of scope, harmful or not worth doing. Explain why.

Check the other factory tickets for duplicates before deciding. Keep the spec
small: smallest change that satisfies the ticket. Size: S (< 1h), M (half a day),
L (needs splitting). Write in the same language as the ticket.
"""


class TriageResult(BaseModel):
    recommendation: Literal["implement", "needs_info", "reject"]
    rationale: str = Field(description="One or two sentences explaining the recommendation")
    kind: Literal["feature", "bug", "chore"]
    size: Literal["S", "M", "L"]
    affected_areas: list[Literal["web", "api", "infra", "docs"]]
    summary: str = Field(description="What is being asked, in one paragraph")
    spec: str = Field(description="Markdown spec for the implementer; empty if not implement")
    acceptance_criteria: list[str]
    questions: list[str] = Field(description="Only when recommendation is needs_info")


def _prompt(ticket: Ticket, comments: list[Comment]) -> str:
    thread = (
        "\n\n".join(f"**{c.author}** ({c.created_at:%Y-%m-%d %H:%M}):\n{c.body}" for c in comments)
        or "_no comments_"
    )
    return f"""Triage ticket #{ticket.id}: {ticket.title}

Reported by: {ticket.author}
Labels: {", ".join(ticket.labels)}

## Description
{ticket.description or "_empty_"}

## Comments
{thread}
"""


async def run_triage(
    tracker: TrackerAdapter, config: AgentConfig, ticket: Ticket, comments: list[Comment]
) -> tuple[TriageResult, AgentRun]:
    server, tool_names = tracker_server(tracker)
    options = ClaudeAgentOptions(
        system_prompt=SYSTEM_PROMPT,
        model=config.model,
        tools=[],  # no built-in tools (no Bash, no file access): tracker tools only
        mcp_servers={"tracker": server},
        allowed_tools=tool_names,
        max_turns=config.max_turns,
        max_budget_usd=config.max_budget_usd,
        output_format={"type": "json_schema", "schema": TriageResult.model_json_schema()},
        setting_sources=[],  # ignore any local CLAUDE.md / settings
    )

    result: ResultMessage | None = None
    async for message in query(prompt=_prompt(ticket, comments), options=options):
        if isinstance(message, ResultMessage):
            result = message

    run = AgentRun(tracker=tracker.name, ticket_id=ticket.id, agent="triage", ok=False)
    if result is not None:
        run.cost_usd = result.total_cost_usd
        run.num_turns = result.num_turns
        run.duration_ms = result.duration_ms
    if result is None or result.is_error or result.structured_output is None:
        detail = (result.errors or result.result or result.subtype) if result else "no result"
        raise RuntimeError(f"triage agent failed: {detail}")

    output = result.structured_output
    if isinstance(output, str):
        output = json.loads(output)
    triage = TriageResult.model_validate(output)
    run.ok = True
    run.output = triage.model_dump()
    return triage, run
