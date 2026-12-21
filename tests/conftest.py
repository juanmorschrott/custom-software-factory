import pytest

from factory.models import FactoryState

STATES = {
    FactoryState.NEEDS_INFO: "label:factory-needs-info",
    FactoryState.NEEDS_APPROVAL: "label:factory-needs-approval",
    FactoryState.APPROVED: "label:factory-approved",
    FactoryState.IN_PROGRESS: "In Progress",
    FactoryState.DONE: "Done",
    FactoryState.REJECTED: "Canceled",
}


@pytest.fixture
def states():
    return dict(STATES)
