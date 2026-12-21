"""Map factory states onto a tracker: as workflow states or as labels.

Each entry in config.yaml `tracker.states` is either
  - "In Progress"            -> a workflow state/status of the tracker, or
  - "label:factory-approved" -> a label on the ticket.

Labels exist because changing a company's Jira/Linear workflow is often not an
option: the human-gate states (needs info, needs approval, approved) can live
in labels while the real work states use the team's existing workflow.

Resolution: a status label wins over the workflow state (moving to a label
state leaves the workflow state untouched); among several labels, the most
advanced one wins; with no match the ticket is NEW.
"""

from __future__ import annotations

from dataclasses import dataclass

from factory.models import FactoryState

LABEL_PREFIX = "label:"


@dataclass(frozen=True)
class Target:
    """What a tracker must do to put a ticket in a factory state."""

    workflow_state: str | None  # set this workflow state (None: leave it as is)
    add_label: str | None  # add this status label
    remove_labels: frozenset[str]  # drop these status labels


class StateMapping:
    def __init__(self, states: dict[FactoryState, str]):
        self._labels: dict[str, FactoryState] = {}
        self._workflow: dict[str, FactoryState] = {}
        self._spec: dict[FactoryState, tuple[str, str]] = {}
        for state, value in states.items():
            if value.startswith(LABEL_PREFIX):
                name = value[len(LABEL_PREFIX) :].strip()
                self._labels[name] = state
                self._spec[state] = ("label", name)
            else:
                self._workflow[value.casefold()] = state
                self._spec[state] = ("workflow", value)

    @property
    def status_labels(self) -> frozenset[str]:
        return frozenset(self._labels)

    @property
    def workflow_states(self) -> list[str]:
        return [name for kind, name in self._spec.values() if kind == "workflow"]

    def resolve(self, workflow_state: str, labels: list[str]) -> FactoryState:
        order = list(FactoryState)
        from_labels = [self._labels[label] for label in labels if label in self._labels]
        if from_labels:
            return max(from_labels, key=order.index)
        return self._workflow.get(workflow_state.casefold(), FactoryState.NEW)

    def target(self, state: FactoryState) -> Target:
        if state not in self._spec:
            raise ValueError(f"factory state '{state}' is not mapped in config.yaml")
        kind, name = self._spec[state]
        if kind == "label":
            return Target(None, name, self.status_labels - {name})
        return Target(name, None, self.status_labels)
