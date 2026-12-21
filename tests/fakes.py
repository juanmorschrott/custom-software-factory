from __future__ import annotations

from datetime import UTC, datetime

from factory.agents.implementer import ImplementationResult
from factory.agents.triage import TriageResult
from factory.delivery import Implementation
from factory.github import CiStatus, FailedCheck, PrState, PullRequest
from factory.models import Comment, FactoryState, Ticket
from factory.store import AgentRun

PR_URL = "https://github.com/o/r/pull/1"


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
    data = {
        "recommendation": recommendation,
        "rationale": "clear request",
        "kind": "feature",
        "size": "S",
        "affected_areas": ["api"],
        "summary": "Add a health endpoint",
        "spec": "GET /health -> 200",
        "acceptance_criteria": ["returns 200"],
        "questions": ["Which port?"] if recommendation == "needs_info" else [],
    }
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


def implementation(status="done", pr_url=PR_URL) -> Implementation:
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


def ci(state="success") -> CiStatus:
    failed = [FailedCheck("backend (api)", "https://ci/1", "FAILED")] if state == "failure" else []
    return CiStatus(state, total=5, failed=failed)


class FakeDelivery:
    """Scripted delivery: implementations, CI results and fixes are consumed in order."""

    def __init__(self, *outcomes, pr_state: PrState | None = None, ci=(), fixes=()):
        self.outcomes = list(outcomes)
        self.pr_state = pr_state  # None: no pull request yet
        self.ci = list(ci)
        self.fixes = list(fixes)
        self.implemented: list[str] = []
        self.fixed: list[CiStatus] = []

    async def implement(self, ticket, comments):
        self.implemented.append(ticket.id)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome.pr_url:
            self.pr_state = "open"
        return outcome

    async def fix(self, ticket, comments, ci):
        self.fixed.append(ci)
        return self.fixes.pop(0)

    async def pull_request(self, ticket):
        if self.pr_state is None:
            return None
        return PullRequest(1, PR_URL, self.pr_state, f"{len(self.fixed):07d}abc")

    async def ci_status(self, pr):
        return self.ci.pop(0)
