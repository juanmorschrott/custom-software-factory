import contextlib

from factory.agents.runner import AgentFailed
from factory.comments import MARKER
from factory.delivery import PublishFailed
from factory.models import AgentRun, FactoryState, Ticket
from factory.orchestrator import MAX_ATTEMPTS, Orchestrator
from factory.store import MemoryStore
from tests.fakes import (
    PR_URL,
    FakeDelivery,
    FakeTracker,
    FakeTriage,
    ci,
    implementation,
    triage_result,
)


def make(*results, state=FactoryState.NEW, delivery=None):
    tracker = FakeTracker(Ticket(id="1", title="Health endpoint", state=state))
    triage = FakeTriage(*results)
    store = MemoryStore()
    delivery = delivery or FakeDelivery()
    orch = Orchestrator(tracker=tracker, store=store, triage=triage, delivery=delivery)
    return orch, tracker, triage, store


async def test_new_ticket_is_triaged_into_needs_approval():
    orch, tracker, _, store = make(triage_result("implement"))
    await orch.tick()

    assert tracker.tickets["1"].state == FactoryState.NEEDS_APPROVAL
    [comment] = tracker.posted["1"]
    assert MARKER in comment.body and "GET /health" in comment.body
    assert store.runs[0].ok and store.transitions[0][3] == FactoryState.NEEDS_APPROVAL


async def test_reject_recommendation_still_waits_for_a_human():
    orch, tracker, *_ = make(triage_result("reject"))
    await orch.tick()
    assert tracker.tickets["1"].state == FactoryState.NEEDS_APPROVAL
    assert "do not implement" in tracker.posted["1"][0].body


async def test_needs_info_waits_for_a_human_reply_then_retriages():
    orch, tracker, triage, _ = make(triage_result("needs_info"), triage_result("implement"))
    await orch.tick()
    assert tracker.tickets["1"].state == FactoryState.NEEDS_INFO

    await orch.tick()  # no reply yet: nothing happens
    assert len(triage.calls) == 1

    await tracker.comment("1", "Port 8000", author="juan")
    await orch.tick()
    assert len(triage.calls) == 2
    assert tracker.tickets["1"].state == FactoryState.NEEDS_APPROVAL
    assert triage.calls[1][1][-1].body == "Port 8000"


async def test_states_waiting_on_humans_are_left_alone():
    for state in (FactoryState.NEEDS_APPROVAL, FactoryState.REJECTED):
        orch, tracker, triage, _ = make(state=state)
        await orch.tick()
        assert triage.calls == [] and tracker.posted["1"] == []


async def test_failures_back_off_and_give_up_with_a_comment(monkeypatch):
    errors = [RuntimeError("boom")] * MAX_ATTEMPTS
    orch, tracker, triage, _ = make(*errors)
    clock = [0.0]
    monkeypatch.setattr("factory.orchestrator.time.monotonic", lambda: clock[0])

    await orch.tick()
    await orch.tick()  # inside backoff window: skipped
    assert len(triage.calls) == 1

    for _ in range(MAX_ATTEMPTS):
        clock[0] += 10_000
        await orch.tick()
    assert len(triage.calls) == MAX_ATTEMPTS
    assert tracker.tickets["1"].state == FactoryState.NEW
    assert "failed 3 times" in tracker.posted["1"][-1].body


async def test_approved_ticket_gets_a_pull_request_then_waits_for_ci():
    delivery = FakeDelivery(implementation("done"), ci=[ci("pending"), ci("success")])
    orch, tracker, _, store = make(state=FactoryState.APPROVED, delivery=delivery)

    await orch.tick()  # implement and open the PR
    assert delivery.implemented == ["1"]
    assert tracker.tickets["1"].state == FactoryState.IN_PROGRESS
    assert (
        PR_URL in tracker.posted["1"][-1].body and "Waiting for CI" in tracker.posted["1"][-1].body
    )
    assert store.runs[0].agent == "implementer"

    await orch.tick()  # CI running
    assert tracker.tickets["1"].state == FactoryState.IN_PROGRESS

    await orch.tick()  # CI green
    assert tracker.tickets["1"].state == FactoryState.IN_REVIEW
    assert "CI passed (5 checks)" in tracker.posted["1"][-1].body
    assert [t[3] for t in store.transitions] == [FactoryState.IN_PROGRESS, FactoryState.IN_REVIEW]


async def test_red_ci_is_fixed_by_the_implementer_before_review():
    delivery = FakeDelivery(
        pr_state="open", ci=[ci("failure"), ci("success")], fixes=[implementation("done")]
    )
    orch, tracker, *_ = make(state=FactoryState.IN_PROGRESS, delivery=delivery)

    await orch.tick()
    assert [c.failed[0].log for c in delivery.fixed] == ["FAILED"]
    assert tracker.tickets["1"].state == FactoryState.IN_PROGRESS
    fix = tracker.posted["1"][-1].body
    assert "CI fix attempt 1/2" in fix and "backend (api)" in fix and "Pushed a fix" in fix

    await orch.tick()
    assert tracker.tickets["1"].state == FactoryState.IN_REVIEW


async def test_ci_that_stays_red_goes_to_a_human_after_the_last_attempt():
    delivery = FakeDelivery(
        pr_state="open",
        ci=[ci("failure")] * 3,
        fixes=[implementation("done"), implementation("done")],
    )
    orch, tracker, *_ = make(state=FactoryState.IN_PROGRESS, delivery=delivery)
    for _ in range(3):
        await orch.tick()

    assert len(delivery.fixed) == 2
    assert tracker.tickets["1"].state == FactoryState.IN_REVIEW
    assert "CI still failing" in tracker.posted["1"][-1].body


async def test_fix_attempts_restart_with_a_new_pull_request():
    delivery = FakeDelivery(pr_state="open", ci=[ci("failure")], fixes=[implementation("done")])
    orch, tracker, *_ = make(state=FactoryState.IN_PROGRESS, delivery=delivery)
    for heading in ("CI fix attempt 1/2", "CI fix attempt 2/2", "pull request opened"):
        await tracker.comment("1", f"## {MARKER} · {heading}")

    await orch.tick()
    assert len(delivery.fixed) == 1 and "attempt 1/2" in tracker.posted["1"][-1].body


async def test_blocked_fix_goes_to_a_human():
    delivery = FakeDelivery(pr_state="open", ci=[ci("failure")], fixes=[implementation("blocked")])
    orch, tracker, *_ = make(state=FactoryState.IN_PROGRESS, delivery=delivery)
    await orch.tick()
    assert tracker.tickets["1"].state == FactoryState.IN_REVIEW
    assert "No fix: spec contradicts the code" in tracker.posted["1"][-1].body


async def test_repository_without_ci_goes_to_review_with_a_warning():
    delivery = FakeDelivery(pr_state="open", ci=[ci("none")])
    orch, tracker, *_ = make(state=FactoryState.IN_PROGRESS, delivery=delivery)
    await orch.tick()
    assert tracker.tickets["1"].state == FactoryState.IN_REVIEW
    assert "No CI checks ran" in tracker.posted["1"][-1].body


async def test_in_progress_without_a_pull_request_is_left_alone():
    orch, tracker, *_ = make(state=FactoryState.IN_PROGRESS, delivery=FakeDelivery())
    await orch.tick()
    assert tracker.tickets["1"].state == FactoryState.IN_PROGRESS and tracker.posted["1"] == []


async def test_blocked_implementation_asks_for_information():
    delivery = FakeDelivery(implementation("blocked"))
    orch, tracker, *_ = make(state=FactoryState.APPROVED, delivery=delivery)
    await orch.tick()
    assert tracker.tickets["1"].state == FactoryState.NEEDS_INFO
    assert "spec contradicts the code" in tracker.posted["1"][-1].body


async def test_implementer_crash_returns_the_ticket_to_approved():
    delivery = FakeDelivery(RuntimeError("git clone failed"))
    orch, tracker, *_ = make(state=FactoryState.APPROVED, delivery=delivery)
    await orch.tick()
    assert tracker.tickets["1"].state == FactoryState.APPROVED


async def test_merged_pull_request_closes_the_ticket():
    for state in (FactoryState.IN_PROGRESS, FactoryState.IN_REVIEW):
        orch, tracker, *_ = make(state=state, delivery=FakeDelivery(pr_state="merged"))
        await orch.tick()
        assert tracker.tickets["1"].state == FactoryState.DONE


async def test_pull_request_closed_unmerged_goes_back_to_a_human():
    orch, tracker, *_ = make(state=FactoryState.IN_REVIEW, delivery=FakeDelivery(pr_state="closed"))
    await orch.tick()
    assert tracker.tickets["1"].state == FactoryState.NEEDS_APPROVAL
    assert "closed without merging" in tracker.posted["1"][-1].body


async def test_open_pull_request_in_review_waits_for_the_human():
    orch, tracker, *_ = make(state=FactoryState.IN_REVIEW, delivery=FakeDelivery(pr_state="open"))
    await orch.tick()
    assert tracker.tickets["1"].state == FactoryState.IN_REVIEW and tracker.posted["1"] == []


async def test_a_failed_agent_run_is_recorded_with_its_cost():
    failed = AgentRun(tracker="fake", ticket_id="1", agent="triage", ok=False, cost_usd=0.4)
    orch, _, _, store = make(AgentFailed(failed, "error_max_budget_usd"))
    await orch.tick()
    assert store.runs == [failed]
    assert failed.error == "error_max_budget_usd"


async def test_a_failure_counts_even_if_it_cannot_be_recorded():
    """Otherwise a broken store means paying for the same agent on every poll, forever."""

    class BrokenStore(MemoryStore):
        async def record_run(self, run):
            raise ConnectionError("database down")

    failed = AgentRun(tracker="fake", ticket_id="1", agent="triage", ok=False, cost_usd=0.4)
    orch, _, triage, _ = make(*[AgentFailed(failed, "boom")] * 5)
    orch.store = BrokenStore()
    for _ in range(5):
        with contextlib.suppress(ConnectionError):
            await orch.tick()
    assert len(triage.calls) == 1  # the other polls fall inside the backoff


async def test_a_run_whose_result_could_not_be_published_is_recorded():
    run = AgentRun(tracker="fake", ticket_id="1", agent="implementer", ok=True, cost_usd=2.0)
    delivery = FakeDelivery(PublishFailed(run, RuntimeError("git push failed")))
    orch, tracker, _, store = make(state=FactoryState.APPROVED, delivery=delivery)
    await orch.tick()
    assert store.runs == [run]
    assert tracker.tickets["1"].state == FactoryState.APPROVED
