"""From approved ticket to a pull request with green CI: checkout, implement,
publish, and fix what CI reports.

Everything here except the agent calls is deterministic code.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from factory.agents.implementer import ImplementationResult, run_implementer
from factory.config import AgentConfig, CiConfig, SandboxConfig
from factory.github import CiStatus, GitHub, PullRequest
from factory.models import Comment, Ticket
from factory.secret_scan import SecretInDiff
from factory.store import AgentRun
from factory.workspace import Workspace, branch_name


@dataclass
class Implementation:
    result: ImplementationResult
    run: AgentRun
    pr_url: str | None = None


class PublishFailed(RuntimeError):
    """The agent did its work, but it could not be published. Carries the paid run."""

    def __init__(self, run: AgentRun, cause: Exception):
        super().__init__(f"could not publish: {type(cause).__name__}: {cause}")
        run.error = str(self)[:2000]
        self.run = run


class Delivery:
    def __init__(
        self,
        workspace: Workspace,
        github: GitHub | None,
        config: AgentConfig,
        tracker_name: str,
        ci: CiConfig | None = None,
        sandbox: SandboxConfig | None = None,
    ):
        self._workspace = workspace
        self._github = github
        self._config = config
        self._tracker_name = tracker_name
        self._ci = ci or CiConfig()
        self._sandbox = sandbox or SandboxConfig()

    async def implement(self, ticket: Ticket, comments: list[Comment]) -> Implementation:
        checkout = await self._workspace.for_ticket(ticket.id)
        result, run = await run_implementer(
            self._config, self._sandbox, checkout, self._tracker_name, ticket, comments
        )
        return await self._deliver(ticket, checkout, result, run)

    async def fix(self, ticket: Ticket, comments: list[Comment], ci: CiStatus) -> Implementation:
        """Run the implementer on the existing branch with the CI failures."""
        checkout = await self._workspace.for_fix(ticket.id)
        result, run = await run_implementer(
            self._config,
            self._sandbox,
            checkout,
            self._tracker_name,
            ticket,
            comments,
            render_failures(ci),
        )
        return await self._deliver(ticket, checkout, result, run)

    async def pull_request(self, ticket: Ticket) -> PullRequest | None:
        if self._github is None:
            return None
        return await self._github.pull_request(branch_name(ticket.id))

    async def ci_status(self, pr: PullRequest) -> CiStatus:
        if self._github is None or not self._ci.wait:
            return CiStatus("none")
        return await self._github.ci_status(pr.head_sha, self._ci.no_checks_grace_seconds)

    async def _deliver(
        self, ticket: Ticket, checkout: Path, result: ImplementationResult, run: AgentRun
    ) -> Implementation:
        """Publish the result. The agent is already paid: a failure must carry its run."""
        try:
            return await self._publish(ticket, checkout, result, run)
        except Exception as exc:
            raise PublishFailed(run, exc) from exc

    async def _publish(
        self, ticket: Ticket, checkout: Path, result: ImplementationResult, run: AgentRun
    ) -> Implementation:
        """Commit, push and open (or update) the PR, unless the agent was blocked."""
        if result.status != "done":
            return Implementation(result, run)
        if self._github is None:
            raise RuntimeError("target.github_token is not set: cannot push or open a PR")
        message = f"{result.pr_title}\n\n{result.summary}\n\nRefs: {ticket.id}"
        try:
            published = await self._workspace.publish(checkout, ticket.id, message)
        except SecretInDiff as leak:
            reason = (
                "Nothing was pushed: gitleaks found possible secrets in the changes "
                f"({', '.join(leak.findings)}). A human should check the checkout."
            )
            return _blocked(result, run, reason)
        if not published:
            reason = "The implementer reported success but changed no files."
            return _blocked(result, run, reason)

        pr_url = await self._github.open_pull_request(
            branch=branch_name(ticket.id),
            base=self._workspace.base_branch,
            title=pr_title(ticket, result),
            body=render_pr_body(ticket, result),
        )
        return Implementation(result, run, pr_url)


def _blocked(result: ImplementationResult, run: AgentRun, reason: str) -> Implementation:
    """The agent said "done", but the factory did not publish it: record that instead."""
    result = result.model_copy(update={"status": "blocked", "blocked_reason": reason})
    run.output = result.model_dump()
    return Implementation(result, run)


def pr_title(ticket: Ticket, result: ImplementationResult) -> str:
    """The agent's title, with the ticket id once (agents sometimes add it themselves)."""
    title = result.pr_title.strip()
    return title if ticket.id in title else f"{title} ({ticket.id})"


def render_failures(ci: CiStatus) -> str:
    """The CI failures as the agent reads them: one section per failed check."""
    sections = [
        f"### Failed check: {check.name}\n{check.url}\n\n```\n{check.log or '(no log)'}\n```"
        for check in ci.failed
    ]
    return "\n\n".join(sections)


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
