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
from factory.delivery import Implementation, PublishFailed
from factory.github import CiStatus, PullRequest
from factory.models import Comment, FactoryState, Ticket
from factory.store import AgentRun, Store
from factory.trackers.base import TrackerAdapter

log = logging.getLogger(__name__)

# Every comment the factory writes carries this visible marker, so it can tell
# its own comments from human replies even when it posts with a person's API key.
# (Visible on purpose: Jira shows HTML comments as plain text.)
MARKER = "🏭 Software factory"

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

# Headings of factory comments the orchestrator reads back (the tracker is the
# only state that survives a restart).
PR_OPENED = "pull request opened"
CI_FIX = "CI fix attempt"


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
        if not _human_replied_after_factory(comments):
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
        attempt = _ci_fix_attempts(comments) + 1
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


def _human_replied_after_factory(comments: list[Comment]) -> bool:
    last_factory = max((i for i, c in enumerate(comments) if MARKER in c.body), default=None)
    if last_factory is None:
        return True
    return any(MARKER not in c.body for c in comments[last_factory + 1 :])


def _ci_fix_attempts(comments: list[Comment]) -> int:
    """CI fixes since the factory last opened a pull request for this ticket."""
    opened = max(
        (i for i, c in enumerate(comments) if MARKER in c.body and PR_OPENED in c.body),
        default=-1,
    )
    return sum(1 for c in comments[opened + 1 :] if MARKER in c.body and CI_FIX in c.body)


def _checks(ci: CiStatus) -> str:
    return "\n".join(f"- ❌ [{check.name}]({check.url})" for check in ci.failed)


def render_spec(result: TriageResult) -> str:
    verdict = {
        "implement": "✅ **Recommendation: implement**",
        "reject": "⛔ **Recommendation: do not implement**",
    }[result.recommendation]
    criteria = "\n".join(f"- [ ] {c}" for c in result.acceptance_criteria) or "_none_"
    areas = ", ".join(result.affected_areas) or "_unknown_"
    return f"""## {MARKER} · triage

{verdict}: {result.rationale}

| Type | Size | Areas |
|---|---|---|
| {result.kind} | {result.size} | {areas} |

### Summary
{result.summary}

### Spec
{result.spec}

### Acceptance criteria
{criteria}

---
_A human decides: move it to **approved** to build it or **rejected** to drop it._"""


def render_questions(result: TriageResult) -> str:
    questions = "\n".join(f"{i}. {q}" for i, q in enumerate(result.questions, 1))
    return f"""## {MARKER} · triage: more information needed

{result.rationale}

{questions}

---
_Answer in a comment and the factory will triage the ticket again._"""


def render_pull_request(impl: Implementation) -> str:
    changes = "\n".join(f"- {c}" for c in impl.result.changes)
    return f"""## {MARKER} · {PR_OPENED}

[{impl.result.pr_title}]({impl.pr_url})

{impl.result.summary}

{changes}

---
_Waiting for CI. The ticket goes to review when it passes; if it fails, the
factory fixes it first._"""


def render_ready(pr: PullRequest, ci: CiStatus) -> str:
    verdict = (
        f"✅ CI passed ({ci.total} checks)"
        if ci.state == "success"
        else "⚠️ No CI checks ran on this pull request"
    )
    return f"""## {MARKER} · ready for review

{verdict}: [pull request #{pr.number}]({pr.url})

---
_A human reviews and merges. The ticket moves to done when the PR is merged._"""


def render_ci_fix(header: str, pr: PullRequest, ci: CiStatus, impl: Implementation) -> str:
    if impl.pr_url:
        outcome = f"Pushed a fix: {impl.result.summary}"
        footer = "_Waiting for CI again._"
    else:
        outcome = f"⚠️ No fix: {impl.result.blocked_reason or impl.result.summary}"
        footer = "_A human takes it from here: fix the pull request, or close it._"
    return f"""## {MARKER} · {header}

CI failed on `{pr.head_sha[:7]}` of [pull request #{pr.number}]({pr.url}):
{_checks(ci)}

{outcome}

---
{footer}"""


def render_ci_exhausted(pr: PullRequest, ci: CiStatus, attempts: int) -> str:
    return f"""## {MARKER} · CI still failing

After {attempts} fix attempts, CI still fails on [pull request #{pr.number}]({pr.url}):
{_checks(ci)}

---
_A human takes it from here: fix the pull request, or close it to send the
ticket back for approval._"""


def render_blocked(impl: Implementation) -> str:
    return f"""## {MARKER} · implementation blocked

{impl.result.blocked_reason or impl.result.summary}

---
_Clarify in a comment: the factory will triage the ticket again._"""
