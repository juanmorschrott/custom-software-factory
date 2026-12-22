import json
import re

import httpx
import pytest

from factory.config import LinearConfig, TrackerConfig
from factory.models import FactoryState
from factory.trackers.linear import LinearError, LinearTracker

TEAM = {
    "id": "team-1",
    "states": {
        "nodes": [
            {"id": "s-todo", "name": "Todo"},
            {"id": "s-prog", "name": "In Progress"},
            {"id": "s-done", "name": "Done"},
            {"id": "s-cancel", "name": "Canceled"},
        ]
    },
}


def node(*labels, state="Todo", identifier="ENG-1"):
    return {
        "id": "uuid-1",
        "identifier": identifier,
        "title": "T",
        "description": "D",
        "url": "u",
        "creator": {"name": "Juan"},
        "state": {"name": state},
        "labels": {"nodes": [{"id": f"l-{n}", "name": n} for n in labels]},
    }


class FakeLinear:
    """Answers each GraphQL operation by name and records every call."""

    def __init__(self, **responses):
        self.responses = responses
        self.calls = []

    def __call__(self, request):
        assert request.headers["Authorization"] == "lin_api_x"
        body = json.loads(request.content)
        match = re.search(r"(?:query|mutation) (\w+)", body["query"])
        assert match, body["query"]
        op = match.group(1)
        self.calls.append((op, body["variables"]))
        answer = self.responses[op]
        return httpx.Response(200, json=answer(body["variables"]) if callable(answer) else answer)


def tracker(fake, states):
    config = TrackerConfig(
        kind="linear", states=states, linear=LinearConfig(api_key="lin_api_x", team="ENG")
    )
    return LinearTracker(config, transport=httpx.MockTransport(fake))


async def test_poll_filters_by_team_and_label_and_resolves_state(states):
    fake = FakeLinear(
        Poll={
            "data": {
                "issues": {
                    "nodes": [
                        node("factory"),
                        node("factory", "factory-approved", identifier="ENG-2"),
                        node("factory", state="In Progress", identifier="ENG-3"),
                    ]
                }
            }
        }
    )
    tickets = await tracker(fake, states).poll()

    assert fake.calls[0][1] == {"team": "ENG", "label": "factory"}
    assert [(t.id, t.state) for t in tickets] == [
        ("ENG-1", FactoryState.NEW),
        ("ENG-2", FactoryState.APPROVED),
        ("ENG-3", FactoryState.IN_PROGRESS),
    ]


async def test_transition_to_label_state_keeps_other_labels_and_workflow(states):
    ctx = {
        "data": {
            "issue": {**node("factory", "bug", "factory-needs-approval"), "team": TEAM},
            "issueLabels": {
                "nodes": [
                    {"id": "l-factory-approved", "name": "factory-approved", "team": None},
                    {"id": "other-team", "name": "factory-approved", "team": {"id": "team-9"}},
                ]
            },
        }
    }
    fake = FakeLinear(Ctx=ctx, Update={"data": {"issueUpdate": {"success": True}}})
    await tracker(fake, states).transition("ENG-1", FactoryState.APPROVED)

    op, variables = fake.calls[-1]
    assert op == "Update" and variables["id"] == "uuid-1"
    assert sorted(variables["input"]["labelIds"]) == ["l-bug", "l-factory", "l-factory-approved"]
    assert "stateId" not in variables["input"]


async def test_transition_to_workflow_state_sets_state_and_drops_status_labels(states):
    ctx = {
        "data": {
            "issue": {**node("factory", "factory-approved"), "team": TEAM},
            "issueLabels": {"nodes": []},
        }
    }
    fake = FakeLinear(Ctx=ctx, Update={"data": {"issueUpdate": {"success": True}}})
    await tracker(fake, states).transition("ENG-1", FactoryState.IN_PROGRESS)

    update = fake.calls[-1][1]["input"]
    assert update == {"labelIds": ["l-factory"], "stateId": "s-prog"}


async def test_graphql_errors_raise(states):
    fake = FakeLinear(Get={"errors": [{"message": "Entity not found"}]})
    with pytest.raises(LinearError, match="Entity not found"):
        await tracker(fake, states).get("ENG-404")


async def test_setup_reports_missing_states_and_creates_labels_with_fix(states):
    team = {
        "data": {
            "teams": {
                "nodes": [
                    {
                        "id": "team-1",
                        "name": "Eng",
                        "states": {"nodes": [{"name": "Todo"}, {"name": "Done"}]},
                    }
                ]
            }
        }
    }
    labels = {"data": {"issueLabels": {"nodes": [{"name": "factory", "team": None}]}}}
    created = {"data": {"issueLabelCreate": {"success": True}}}
    fake = FakeLinear(Team=team, Labels=labels, CreateLabel=created)

    problems = await tracker(fake, states).setup(fix=True)

    assert problems == [
        "workflow state 'In Progress' missing in team ENG: create it in Linear or map that "
        "factory state to a label in config.yaml",
        "workflow state 'Canceled' missing in team ENG: create it in Linear or map that "
        "factory state to a label in config.yaml",
    ]
    created_names = [v["input"]["name"] for op, v in fake.calls if op == "CreateLabel"]
    assert created_names == [
        "factory-approved",
        "factory-in-review",
        "factory-needs-approval",
        "factory-needs-info",
    ]
