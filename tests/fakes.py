from __future__ import annotations

from datetime import UTC, datetime

from factory.agents.implementer import ImplementationResult
from factory.agents.triage import TriageResult
from factory.delivery import Implementation
from factory.models import Comment, FactoryState, Ticket
from factory.store import AgentRun


class FakeTracker:
    name = "fake"

    def __init__(self, *tickets: Ticket):
        self.tickets = {t.id: t for t in tickets}
        self.posted: dict[str, list[Comment]] = {t.id: [] for t in tickets}

    async def poll(self):
        return [t for t in self.tickets.values() if not t.state.is_terminal]

    async def get(self, ticket_id):
        return self.tickets[ticket_id]

    async def comments(self, ticket_id):
        return list(self.posted[ticket_id])

    async def comment(self, ticket_id, body, author="factory"):
        self.posted[ticket_id].append(
            Comment(author=author, body=body, created_at=datetime.now(UTC))
        )

    async def transition(self, ticket_id, state: FactoryState):
        self.tickets[ticket_id] = self.tickets[ticket_id].model_copy(update={"state": state})

    async def setup(self, fix=False):
        return []

    async def aclose(self):
        pass


def triage_result(recommendation="implement", **overrides) -> TriageResult:
    data = dict(
        recommendation=recommendation,
        rationale="clear request",
        kind="feature",
        size="S",
        affected_areas=["api"],
        summary="Add a health endpoint",
        spec="GET /health -> 200",
        acceptance_criteria=["returns 200"],
        questions=["Which port?"] if recommendation == "needs_info" else [],
    )
    data.update(overrides)
    return TriageResult(**data)


class FakeTriage:
    def __init__(self, *results: TriageResult):
        self.results = list(results)
        self.calls: list[tuple[Ticket, list[Comment]]] = []

    async def __call__(self, ticket, comments):
        self.calls.append((ticket, comments))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result, AgentRun(
            tracker="fake", ticket_id=ticket.id, agent="triage", ok=True, cost_usd=0.01
        )


def implementation(status="done", pr_url="https://github.com/o/r/pull/1") -> Implementation:
    result = ImplementationResult(
        status=status,
        pr_title="Add health endpoint",
        summary="Adds GET /health",
        changes=["api/Health.java: new endpoint"],
        verification=["mvn test: passed"],
        blocked_reason="spec contradicts the code" if status == "blocked" else "",
    )
    run = AgentRun(tracker="fake", ticket_id="1", agent="implementer", ok=True)
    return Implementation(result, run, pr_url if status == "done" else None)


class FakeDelivery:
    def __init__(self, *outcomes, review=None):
        self.outcomes = list(outcomes)
        self.review = review
        self.implemented: list[str] = []

    async def implement(self, ticket, comments):
        self.implemented.append(ticket.id)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def review_state(self, ticket):
        return self.review
