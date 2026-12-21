"""Triage agent: reads the target repo and turns a raw ticket into a spec."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from claude_agent_sdk import ClaudeAgentOptions
from pydantic import BaseModel, Field

from factory.agents.runner import format_thread, run_structured, workspace_guard
from factory.config import AgentConfig
from factory.models import Comment, Ticket
from factory.store import AgentRun
from factory.tools.tracker_tools import tracker_server
from factory.trackers.base import TrackerAdapter

SYSTEM_PROMPT = """\
You are the triage engineer of an AI software factory. The target repository is
checked out (read-only) in your working directory. It may use any stack.

Before deciding, learn the project: read AGENTS.md or CLAUDE.md if present, the
README, and the code the ticket touches. Specs must reference real paths.

Decide one of:
- "implement": clear and worth building. Write a short, concrete spec and
  testable acceptance criteria an implementer agent can follow.
- "needs_info": something essential is ambiguous or missing. Ask at most 3
  precise questions; do not guess.
- "reject": duplicate, out of scope, harmful or not worth doing. Explain why.

Check the other factory tickets for duplicates. Keep the spec to the smallest
change that satisfies the ticket. Size: S (< 1h), M (half a day), L (must be
split: say how in the rationale). Write in the same language as the ticket.
"""


class TriageResult(BaseModel):
    recommendation: Literal["implement", "needs_info", "reject"]
    rationale: str = Field(description="One or two sentences explaining the recommendation")
    kind: Literal["feature", "bug", "chore"]
    size: Literal["S", "M", "L"]
    affected_areas: list[str] = Field(description="Modules or top-level paths touched")
    summary: str = Field(description="What is being asked, in one paragraph")
    spec: str = Field(description="Markdown spec for the implementer; empty if not implement")
    acceptance_criteria: list[str]
    questions: list[str] = Field(description="Only when recommendation is needs_info")


def _prompt(ticket: Ticket, comments: list[Comment], repo: str) -> str:
    return f"""Triage ticket {ticket.id} for repository {repo}: {ticket.title}

Reported by: {ticket.author}
Labels: {", ".join(ticket.labels)}

## Description
{ticket.description or "_empty_"}

## Comments
{format_thread(comments)}
"""


async def run_triage(
    tracker: TrackerAdapter,
    config: AgentConfig,
    repo: str,
    checkout: Path,
    ticket: Ticket,
    comments: list[Comment],
) -> tuple[TriageResult, AgentRun]:
    server, tracker_tools = tracker_server(tracker)
    read_only = ["Read", "Glob", "Grep"]
    options = ClaudeAgentOptions(
        system_prompt=SYSTEM_PROMPT,
        model=config.model,
        cwd=str(checkout),
        tools=read_only,  # no Bash, no edits
        mcp_servers={"tracker": server},
        allowed_tools=[*read_only, *tracker_tools],
        hooks=workspace_guard(checkout),
        max_turns=config.max_turns,
        max_budget_usd=config.max_budget_usd,
    )
    return await run_structured(
        agent="triage",
        tracker=tracker.name,
        ticket_id=ticket.id,
        prompt=_prompt(ticket, comments, repo),
        schema=TriageResult,
        options=options,
    )
