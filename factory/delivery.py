"""From approved ticket to pull request: checkout, implement, publish.

Everything here except the agent call is deterministic code.
"""

from __future__ import annotations

from dataclasses import dataclass

from factory.agents.implementer import ImplementationResult, run_implementer
from factory.config import AgentConfig
from factory.github import GitHub, PrState
from factory.models import Comment, Ticket
from factory.store import AgentRun
from factory.workspace import Workspace, branch_name


@dataclass
class Implementation:
    result: ImplementationResult
    run: AgentRun
    pr_url: str | None = None


class Delivery:
    def __init__(
        self, workspace: Workspace, github: GitHub | None, config: AgentConfig, tracker_name: str
    ):
        self._workspace = workspace
        self._github = github
        self._config = config
        self._tracker_name = tracker_name

    async def implement(self, ticket: Ticket, comments: list[Comment]) -> Implementation:
        checkout = await self._workspace.for_ticket(ticket.id)
        result, run = await run_implementer(
            self._config, checkout, self._tracker_name, ticket, comments
        )
        if result.status != "done":
            return Implementation(result, run)

        if self._github is None:
            raise RuntimeError("target.github_token is not set: cannot push or open a PR")
        message = f"{result.pr_title}\n\n{result.summary}\n\nRefs: {ticket.id}"
        if not await self._workspace.publish(checkout, ticket.id, message):
            result.status = "blocked"
            result.blocked_reason = "The implementer reported success but changed no files."
            return Implementation(result, run)

        pr_url = await self._github.open_pull_request(
            branch=branch_name(ticket.id),
            base=self._workspace.base_branch,
            title=f"{result.pr_title} ({ticket.id})",
            body=render_pr_body(ticket, result),
        )
        return Implementation(result, run, pr_url)

    async def review_state(self, ticket: Ticket) -> PrState | None:
        if self._github is None:
            return None
        return await self._github.pull_request_state(branch_name(ticket.id))


def render_pr_body(ticket: Ticket, result: ImplementationResult) -> str:
    changes = "\n".join(f"- {c}" for c in result.changes)
    checks = "\n".join(f"- {v}" for v in result.verification) or "- _none run_"
    return f"""{result.summary}

**Ticket:** [{ticket.id}]({ticket.url}) {ticket.title}

## Changes
{changes}

## Verification
{checks}

---
🏭 Opened by the software factory. A human reviews and merges.
"""
