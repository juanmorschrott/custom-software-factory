from factory.models import FactoryState, Ticket
from factory.orchestrator import MARKER, MAX_ATTEMPTS, Orchestrator
from factory.store import MemoryStore
from tests.fakes import FakeTracker, FakeTriage, triage_result


def make(*results, state=FactoryState.NEW):
    tracker = FakeTracker(Ticket(id="1", title="Health endpoint", state=state))
    triage = FakeTriage(*results)
    store = MemoryStore()
    return Orchestrator(tracker=tracker, store=store, triage=triage), tracker, triage, store


async def test_new_ticket_is_triaged_into_needs_approval():
    orch, tracker, triage, store = make(triage_result("implement"))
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
    for state in (FactoryState.NEEDS_APPROVAL, FactoryState.APPROVED, FactoryState.IN_REVIEW):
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
