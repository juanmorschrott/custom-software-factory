"""Implementer agent: makes the approved change in a fresh checkout of the target repo."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from claude_agent_sdk import ClaudeAgentOptions
from pydantic import BaseModel, Field

from factory.agents.runner import format_thread, run_structured, workspace_guard
from factory.config import AgentConfig
from factory.models import Comment, Ticket
from factory.store import AgentRun

SYSTEM_PROMPT = """\
You are the implementer of an AI software factory. A fresh checkout of the target
repository, on a branch for this ticket, is your working directory. It may use
any stack.

1. Read AGENTS.md or CLAUDE.md if present, and follow those conventions strictly.
2. Implement the approved spec (the factory's latest triage comment) with the
   smallest change that meets every acceptance criterion. Do not refactor or
   touch unrelated code.
3. Add or update tests when the change has behaviour.
4. Run the project's checks (build, tests, linters) as the repository documents
   them. If a tool is missing in this environment, say so in `verification`
   instead of skipping silently.
5. Do not commit, push or open pull requests: the factory does that.

Report "blocked" (and leave the tree as clean as possible) if the spec is wrong,
contradicts the code, or cannot be done safely. Write in English.
"""


class ImplementationResult(BaseModel):
    status: Literal["done", "blocked"]
    pr_title: str = Field(description="Imperative, under 70 characters")
    summary: str = Field(description="What changed and why, one paragraph")
    changes: list[str] = Field(description="One line per notable change, with paths")
    verification: list[str] = Field(description="Each check run and its outcome")
    blocked_reason: str = Field(default="", description="Only when status is blocked")


def _prompt(ticket: Ticket, comments: list[Comment]) -> str:
    return f"""Implement ticket {ticket.id}: {ticket.title}
Ticket URL: {ticket.url}

## Description
{ticket.description or "_empty_"}

## Comments (the approved spec is the latest factory triage)
{format_thread(comments)}
"""


async def run_implementer(
    config: AgentConfig, checkout: Path, tracker_name: str, ticket: Ticket, comments: list[Comment]
) -> tuple[ImplementationResult, AgentRun]:
    tools = ["Read", "Write", "Edit", "Glob", "Grep", "Bash"]
    options = ClaudeAgentOptions(
        system_prompt=SYSTEM_PROMPT,
        model=config.model,
        cwd=str(checkout),
        tools=tools,
        allowed_tools=tools,
        hooks=workspace_guard(checkout),
        max_turns=config.max_turns,
        max_budget_usd=config.max_budget_usd,
    )
    return await run_structured(
        agent="implementer",
        tracker=tracker_name,
        ticket_id=ticket.id,
        prompt=_prompt(ticket, comments),
        schema=ImplementationResult,
        options=options,
    )
