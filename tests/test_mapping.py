import pytest

from factory.models import FactoryState
from factory.trackers.mapping import StateMapping


def test_resolve_new_when_nothing_matches(states):
    assert StateMapping(states).resolve("Todo", ["factory"]) == FactoryState.NEW


def test_resolve_workflow_state_case_insensitive(states):
    assert StateMapping(states).resolve("in progress", []) == FactoryState.IN_PROGRESS


def test_status_label_wins_over_workflow_state(states):
    mapping = StateMapping(states)
    assert mapping.resolve("In Progress", ["factory-needs-info"]) == FactoryState.NEEDS_INFO


def test_most_advanced_label_wins(states):
    labels = ["factory-needs-info", "factory-approved"]
    assert StateMapping(states).resolve("Todo", labels) == FactoryState.APPROVED


def test_target_label_state_swaps_labels_only(states):
    target = StateMapping(states).target(FactoryState.APPROVED)
    assert target.workflow_state is None and target.add_label == "factory-approved"
    assert target.remove_labels == {
        "factory-needs-info",
        "factory-needs-approval",
        "factory-in-review",
    }


def test_target_workflow_state_clears_all_status_labels(states):
    target = StateMapping(states).target(FactoryState.IN_PROGRESS)
    assert target.workflow_state == "In Progress" and target.add_label is None
    assert len(target.remove_labels) == 4


def test_unmapped_state_is_an_error(states):
    del states[FactoryState.IN_REVIEW]
    with pytest.raises(ValueError, match="in_review"):
        StateMapping(states).target(FactoryState.IN_REVIEW)
