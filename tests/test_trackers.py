import json

from factory.agents.tracker_tools import tracker_server, tracker_tools
from factory.config import JiraConfig, LinearConfig, TrackerConfig
from factory.models import FactoryState, Ticket
from factory.trackers import build_tracker
from factory.trackers.jira import JiraTracker
from factory.trackers.linear import LinearTracker
from factory.trackers.offline import OfflineTracker
from tests.fakes import FakeTracker


def test_build_tracker_picks_the_configured_kind(states):
    linear = TrackerConfig(
        kind="linear", states=states, linear=LinearConfig(api_key="k", team="JUA")
    )
    jira = TrackerConfig(
        kind="jira",
        states=states,
        jira=JiraConfig(url="https://x.atlassian.net", email="e", api_token="t", project="ENG"),
    )
    assert isinstance(build_tracker(linear), LinearTracker)
    assert isinstance(build_tracker(jira), JiraTracker)


async def test_offline_tracker_writes_nothing(capsys):
    tracker = OfflineTracker(Ticket(id="TRY-1", title="t"))
    assert [t.id for t in await tracker.poll()] == ["TRY-1"]
    assert (await tracker.get("TRY-1")).title == "t"
    assert await tracker.comments("TRY-1") == []
    await tracker.comment("TRY-1", "hello")
    await tracker.transition("TRY-1", FactoryState.DONE)
    assert await tracker.setup() == []
    await tracker.aclose()
    assert capsys.readouterr().out == "hello\n[TRY-1 -> done]\n"


async def test_tracker_tools_are_read_only_views():
    tracker = FakeTracker(Ticket(id="1", title="Health endpoint"))
    await tracker.comment("1", "Port 8000", author="juan")
    server, names = tracker_server(tracker)
    assert names == [
        "mcp__tracker__list_factory_tickets",
        "mcp__tracker__get_ticket",
        "mcp__tracker__list_comments",
    ]
    assert server["name"] == "tracker"

    tools = {t.name: t.handler for t in tracker_tools(tracker)}

    async def call(name, **args):
        result = await tools[name](args)
        return json.loads(result["content"][0]["text"])

    assert await call("list_factory_tickets") == [
        {"id": "1", "title": "Health endpoint", "state": "new"}
    ]
    assert (await call("get_ticket", ticket_id="1"))["title"] == "Health endpoint"
    assert [c["body"] for c in await call("list_comments", ticket_id="1")] == ["Port 8000"]
