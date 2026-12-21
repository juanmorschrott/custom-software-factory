"""Polling loop + state machine.

The orchestrator is deterministic: it decides every state change and every
comment the factory posts. Agents only do the thinking and return structured
results; they never move tickets themselves.

    NEW ─triage─► NEEDS_APPROVAL ─human─► APPROVED ─implementer─► IN_PROGRESS ─PR─► IN_REVIEW
     ▲    └─────► NEEDS_INFO ◄─── implementer blocked                     merged ─► DONE
     └─ human answers in a comment ─┘                       closed unmerged ─► NEEDS_APPROVAL

Agent runs are awaited inline, one ticket at a time: simple and predictable for
an MVP. If the process dies mid-implementation the ticket stays IN_PROGRESS;
approve it again to retry.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from factory.agents.triage import TriageResult
from factory.delivery import Implementation
from factory.github import PrState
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

    async def review_state(self, ticket: Ticket) -> PrState | None: ...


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
            FactoryState.IN_REVIEW: self._on_in_review,
        }.get(ticket.state)
        if handler is None:
            return  # waiting on a human, or a later phase
        if not self._may_attempt(ticket.id):
            return
        try:
            await handler(ticket)
            self._failures.pop(ticket.id, None)
        except Exception as exc:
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
            await self.tracker.comment(ticket.id, render_pull_request(impl))
            await self._move(ticket, FactoryState.IN_REVIEW, f"PR opened: {impl.pr_url}")
        else:
            await self.tracker.comment(ticket.id, render_blocked(impl))
            await self._move(ticket, FactoryState.NEEDS_INFO, "implementer blocked")

    async def _on_in_review(self, ticket: Ticket) -> None:
        state = await self.delivery.review_state(ticket)
        if state == "merged":
            await self._move(ticket, FactoryState.DONE, "PR merged")
        elif state == "closed":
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
    return f"""## {MARKER} · pull request ready for review

[{impl.result.pr_title}]({impl.pr_url})

{impl.result.summary}

{changes}

---
_A human reviews and merges. The ticket moves to done when the PR is merged._"""


def render_blocked(impl: Implementation) -> str:
    return f"""## {MARKER} · implementation blocked

{impl.result.blocked_reason or impl.result.summary}

---
_Clarify in a comment: the factory will triage the ticket again._"""
