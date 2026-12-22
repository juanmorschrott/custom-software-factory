"""Polling loop + state machine.

The orchestrator is deterministic: it decides every state change and every
comment the factory posts. Agents only do the thinking and return structured
results; they never move tickets themselves.

    NEW ─triage─► NEEDS_APPROVAL ─human─► APPROVED ─implementer─► IN_PROGRESS ─CI green─► IN_REVIEW
     ▲    └─────► NEEDS_INFO ◄── implementer blocked          CI red: fix ↺      merged ─► DONE
     └─ human answers in a comment ─┘                       closed unmerged ─► NEEDS_APPROVAL

IN_PROGRESS means "the factory owns the pull request": it waits for CI and, when
CI fails, runs the implementer again with the failed logs, up to
`ci.max_fix_attempts` times. Only then does a human get the ticket.

Agent runs are awaited inline, one ticket at a time: simple and predictable for
an MVP. If the process dies mid-implementation the ticket stays IN_PROGRESS
without a PR; approve it again to retry.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from factory.agents.runner import AgentFailed
from factory.agents.triage import TriageResult
from factory.comments import (
    CI_FIX,
    MARKER,
    ci_fix_attempts,
    human_replied_after_factory,
    render_blocked,
    render_ci_exhausted,
    render_ci_fix,
    render_pull_request,
    render_questions,
    render_ready,
    render_spec,
)
from factory.delivery import Implementation, PublishFailed
from factory.github import CiStatus, PullRequest
from factory.models import AgentRun, Comment, FactoryState, Ticket
from factory.store import Store
from factory.trackers.base import TrackerAdapter

log = logging.getLogger(__name__)

TriageFn = Callable[[Ticket, list[Comment]], Awaitable[tuple[TriageResult, AgentRun]]]


class DeliveryPort(Protocol):
    """Turns an approved ticket into a pull request (see factory/delivery.py)."""

    async def implement(self, ticket: Ticket, comments: list[Comment]) -> Implementation: ...

    async def fix(
        self, ticket: Ticket, comments: list[Comment], ci: CiStatus
    ) -> Implementation: ...

    async def pull_request(self, ticket: Ticket) -> PullRequest | None: ...

    async def ci_status(self, pr: PullRequest) -> CiStatus: ...


MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 60


@dataclass
class _Failures:
    count: int = 0
    retry_at: float = 0.0


@dataclass
class Orchestrator:
    tracker: TrackerAdapter
    store: Store
    triage: TriageFn
    delivery: DeliveryPort
    poll_interval: int = 15
    max_ci_fixes: int = 2
    _failures: dict[str, _Failures] = field(default_factory=dict)

    async def run_forever(self) -> None:
        log.info(
            "orchestrator started: tracker=%s every %ss", self.tracker.name, self.poll_interval
        )
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("tick failed")
            await asyncio.sleep(self.poll_interval)

    async def tick(self) -> None:
        tickets = await self.tracker.poll()
        log.debug("polled %d tickets", len(tickets))
        for ticket in tickets:
            await self.handle(ticket)

    async def handle(self, ticket: Ticket) -> None:
        handler = {
            FactoryState.NEW: self._on_new,
            FactoryState.NEEDS_INFO: self._on_needs_info,
            FactoryState.APPROVED: self._on_approved,
            FactoryState.IN_PROGRESS: self._on_in_progress,
            FactoryState.IN_REVIEW: self._on_in_review,
        }.get(ticket.state)
        if handler is None:
            return  # waiting on a human, or a later phase
        if not self._may_attempt(ticket.id):
            return
        try:
            await handler(ticket)
            self._failures.pop(ticket.id, None)
        except Exception as exc:  # noqa: BLE001 - one bad ticket must not stop the loop
            await self._record_failure(ticket, exc)

    # --- handlers ------------------------------------------------------------

    async def _on_new(self, ticket: Ticket) -> None:
        await self._run_triage(ticket, await self.tracker.comments(ticket.id))

    async def _on_needs_info(self, ticket: Ticket) -> None:
        comments = await self.tracker.comments(ticket.id)
        if not human_replied_after_factory(comments):
            return
        log.info("%s: human answered, re-running triage", ticket.id)
        await self._run_triage(ticket, comments)

    async def _on_approved(self, ticket: Ticket) -> None:
        comments = await self.tracker.comments(ticket.id)
        ticket = await self._move(ticket, FactoryState.IN_PROGRESS, "implementer started")
        try:
            impl = await self.delivery.implement(ticket, comments)
        except Exception:
            await self._move(ticket, FactoryState.APPROVED, "implementer failed: will retry")
            raise
        await self.store.record_run(impl.run)

        if impl.pr_url:
            # Stays IN_PROGRESS: _on_in_progress hands it to review once CI is green.
            await self.tracker.comment(ticket.id, render_pull_request(impl))
            log.info("%s: PR opened %s, waiting for CI", ticket.id, impl.pr_url)
        else:
            await self.tracker.comment(ticket.id, render_blocked(impl))
            await self._move(ticket, FactoryState.NEEDS_INFO, "implementer blocked")

    async def _on_in_progress(self, ticket: Ticket) -> None:
        pr = await self.delivery.pull_request(ticket)
        if pr is None:
            return  # interrupted before the PR: a human approves it again
        if pr.state != "open":
            await self._on_pr_finished(ticket, pr)
            return
        ci = await self.delivery.ci_status(pr)
        if ci.state == "pending":
            return
        if ci.state in ("success", "none"):
            await self.tracker.comment(ticket.id, render_ready(pr, ci))
            await self._move(ticket, FactoryState.IN_REVIEW, f"CI {ci.state}: {pr.url}")
            return

        comments = await self.tracker.comments(ticket.id)
        attempt = ci_fix_attempts(comments) + 1
        if attempt > self.max_ci_fixes:
            await self.tracker.comment(ticket.id, render_ci_exhausted(pr, ci, self.max_ci_fixes))
            await self._move(ticket, FactoryState.IN_REVIEW, "CI still failing: needs a human")
            return

        log.info("%s: CI failed on %s, fix attempt %d", ticket.id, pr.head_sha[:7], attempt)
        impl = await self.delivery.fix(ticket, comments, ci)
        await self.store.record_run(impl.run)
        header = f"{CI_FIX} {attempt}/{self.max_ci_fixes}"
        await self.tracker.comment(ticket.id, render_ci_fix(header, pr, ci, impl))
        if not impl.pr_url:
            await self._move(ticket, FactoryState.IN_REVIEW, "CI fix blocked: needs a human")

    async def _on_in_review(self, ticket: Ticket) -> None:
        pr = await self.delivery.pull_request(ticket)
        if pr is not None and pr.state != "open":
            await self._on_pr_finished(ticket, pr)

    async def _on_pr_finished(self, ticket: Ticket, pr: PullRequest) -> None:
        if pr.state == "merged":
            await self._move(ticket, FactoryState.DONE, "PR merged")
            return
        await self.tracker.comment(
            ticket.id,
            f"**{MARKER}** · The pull request was closed without merging. Move the ticket "
            "to **approved** to try again, or **rejected** to drop it.",
        )
        await self._move(ticket, FactoryState.NEEDS_APPROVAL, "PR closed unmerged")

    # --- steps ---------------------------------------------------------------

    async def _run_triage(self, ticket: Ticket, comments: list[Comment]) -> None:
        log.info("%s: triage '%s'", ticket.id, ticket.title)
        result, run = await self.triage(ticket, comments)
        await self.store.record_run(run)

        if result.recommendation == "needs_info":
            await self.tracker.comment(ticket.id, render_questions(result))
            await self._move(ticket, FactoryState.NEEDS_INFO, "triage: needs info")
        else:
            await self.tracker.comment(ticket.id, render_spec(result))
            await self._move(
                ticket, FactoryState.NEEDS_APPROVAL, f"triage: recommends {result.recommendation}"
            )

    async def _move(self, ticket: Ticket, dst: FactoryState, note: str) -> Ticket:
        await self.tracker.transition(ticket.id, dst)
        await self.store.record_transition(self.tracker.name, ticket.id, ticket.state, dst, note)
        log.info("%s: %s -> %s (%s)", ticket.id, ticket.state, dst, note)
        return ticket.model_copy(update={"state": dst})

    # --- failure handling ----------------------------------------------------

    def _may_attempt(self, ticket_id: str) -> bool:
        failures = self._failures.get(ticket_id)
        if failures is None:
            return True
        return failures.count < MAX_ATTEMPTS and time.monotonic() >= failures.retry_at

    async def _record_failure(self, ticket: Ticket, exc: Exception) -> None:
        # Count first: whatever fails below, the ticket must not skip its backoff.
        failures = self._failures.setdefault(ticket.id, _Failures())
        failures.count += 1
        failures.retry_at = time.monotonic() + BACKOFF_SECONDS * failures.count
        log.exception(
            "%s failed in state %s (attempt %d/%d)",
            ticket.id,
            ticket.state,
            failures.count,
            MAX_ATTEMPTS,
        )
        if isinstance(exc, AgentFailed | PublishFailed):
            await self.store.record_run(exc.run)  # a failed attempt still costs money
        if failures.count == MAX_ATTEMPTS:
            await self.tracker.comment(
                ticket.id,
                f"**{MARKER}** · ⚠️ The factory failed {MAX_ATTEMPTS} times on this ticket "
                f"(`{type(exc).__name__}: {exc}`). Restart the orchestrator to retry.",
            )
