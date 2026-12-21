"""Implementer agent: makes the approved change in a fresh checkout of the target repo."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from claude_agent_sdk import ClaudeAgentOptions
from pydantic import BaseModel, Field

from factory.agents.runner import (
    format_thread,
    run_structured,
    sandbox_settings,
    workspace_guard,
)
from factory.config import AgentConfig, SandboxConfig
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
3. Add or update tests when the change has behaviour: unit tests and, where the
   repository has them, integration tests.
4. Run the project's checks (build, tests, linters) as the repository documents
   them. Some checks may not run here (for example tests that need Docker): write
   them anyway and say so in `verification`. The pull request's CI runs every
   check, and the factory sends you its failures to fix.
5. Do not commit, push or open pull requests: the factory does that.

Report "blocked" (and leave the tree as clean as possible) if the spec is wrong,
contradicts the code, or cannot be done safely. Write in English.
"""


class ImplementationResult(BaseModel):
    status: Literal["done", "blocked"]
    pr_title: str = Field(
        description="Imperative, under 70 characters, without the ticket id (the factory adds it)"
    )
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


def _fix_prompt(ticket: Ticket, comments: list[Comment], ci_failures: str) -> str:
    return f"""{_prompt(ticket, comments)}
## CI failed on your pull request
Your implementation of this ticket is already committed on the current branch,
and the pull request's CI failed. Fix the cause with the smallest change: in the
code, the tests or the build, whichever is wrong. Do not weaken, skip or delete
tests to make them pass. Report "blocked" if the failure is unrelated to this
ticket (flaky infrastructure, a defect already on the base branch).

`pr_title` and `summary` describe the whole pull request after your fix.

{ci_failures}
"""


def implementer_options(
    config: AgentConfig, checkout: Path, sandbox: SandboxConfig
) -> ClaudeAgentOptions:
    """Tools and guard rails of the implementer (also used by scripts/sandbox_probe.py)."""
    tools = ["Read", "Write", "Edit", "Glob", "Grep", "Bash"]
    return ClaudeAgentOptions(
        system_prompt=SYSTEM_PROMPT,
        model=config.model,
        cwd=str(checkout),
        tools=tools,
        allowed_tools=tools,
        hooks=workspace_guard(checkout),
        sandbox=sandbox_settings(sandbox, checkout),
        max_turns=config.max_turns,
        max_budget_usd=config.max_budget_usd,
    )


async def run_implementer(
    config: AgentConfig,
    sandbox: SandboxConfig,
    checkout: Path,
    tracker_name: str,
    ticket: Ticket,
    comments: list[Comment],
    ci_failures: str | None = None,
) -> tuple[ImplementationResult, AgentRun]:
    """Implement the ticket, or, given `ci_failures`, fix the existing branch."""
    options = implementer_options(config, checkout, sandbox)
    return await run_structured(
        agent="ci-fixer" if ci_failures else "implementer",
        tracker=tracker_name,
        ticket_id=ticket.id,
        prompt=_fix_prompt(ticket, comments, ci_failures)
        if ci_failures
        else _prompt(ticket, comments),
        schema=ImplementationResult,
        options=options,
    )
