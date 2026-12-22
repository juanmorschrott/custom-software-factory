import json

import httpx
import pytest

from factory.config import JiraConfig, TrackerConfig
from factory.models import FactoryState
from factory.trackers.jira import JiraError, JiraTracker, adf_to_text, markdown_to_jira


def adf(text):
    return {
        "type": "doc",
        "version": 1,
        "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}],
    }


def issue(*labels, status="To Do", key="ENG-1"):
    return {
        "key": key,
        "fields": {
            "summary": "S",
            "description": adf("Desc"),
            "labels": list(labels),
            "status": {"name": status},
            "reporter": {"displayName": "Juan"},
        },
    }


def tracker(handler, states):
    config = TrackerConfig(
        kind="jira",
        states=states,
        jira=JiraConfig(
            url="https://acme.atlassian.net/", email="e@x", api_token="t", project="ENG"
        ),
    )
    return JiraTracker(config, transport=httpx.MockTransport(handler))


async def test_poll_uses_enhanced_search_with_jql(states):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200, json={"issues": [issue("factory"), issue("factory", "factory-approved")]}
        )

    tickets = await tracker(handler, states).poll()
    assert seen[0].url.path == "/rest/api/3/search/jql"
    jql = json.loads(seen[0].content)["jql"]
    assert 'project = "ENG"' in jql and 'labels = "factory"' in jql
    assert [t.state for t in tickets] == [FactoryState.NEW, FactoryState.APPROVED]
    assert tickets[0].description.strip() == "Desc"
    assert tickets[0].url == "https://acme.atlassian.net/browse/ENG-1"


async def test_transition_to_label_state_only_edits_labels(states):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(204)

    await tracker(handler, states).transition("ENG-1", FactoryState.APPROVED)
    [put] = calls
    ops = json.loads(put.content)["update"]["labels"]
    assert {"add": "factory-approved"} in ops
    assert {"remove": "factory-needs-approval"} in ops and len(ops) == 4


async def test_transition_to_workflow_state_uses_matching_transition(states):
    calls = []

    def handler(request):
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "transitions": [
                        {"id": "11", "to": {"name": "In Progress"}},
                        {"id": "31", "to": {"name": "Done"}},
                    ]
                },
            )
        return httpx.Response(204)

    await tracker(handler, states).transition("ENG-1", FactoryState.IN_PROGRESS)
    assert [c.method for c in calls] == ["GET", "POST", "PUT"]  # labels only once it has moved
    post = calls[1]
    assert post.url.path == "/rest/api/3/issue/ENG-1/transitions"
    assert json.loads(post.content) == {"transition": {"id": "11"}}


def only_done_from(status, methods):
    """A Jira issue in `status`, from which the workflow only leads to Done."""

    def handler(request):
        methods.append(request.method)
        if request.url.path.endswith("/transitions"):
            return httpx.Response(200, json={"transitions": [{"id": "31", "to": {"name": "Done"}}]})
        if request.method == "GET":
            return httpx.Response(200, json=issue("factory", "factory-approved", status=status))
        return httpx.Response(204)

    return handler


async def test_missing_transition_is_a_clear_error_and_keeps_the_labels(states):
    methods = []
    jira = tracker(only_done_from("To Do", methods), states)
    with pytest.raises(JiraError, match="no transition to 'In Progress'"):
        await jira.transition("ENG-1", FactoryState.IN_PROGRESS)
    assert "PUT" not in methods  # without factory-approved, the human's approval is lost


async def test_an_issue_already_in_the_status_only_changes_labels(states):
    """A retry: Jira offers no transition from a status to itself."""
    methods = []
    jira = tracker(only_done_from("In Progress", methods), states)
    await jira.transition("ENG-1", FactoryState.IN_PROGRESS)
    assert "PUT" in methods and "POST" not in methods


async def test_comments_are_posted_as_wiki_markup_via_v2(states):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(201, json={})

    await tracker(handler, states).comment("ENG-1", "## Title\n- [ ] **done** `x`")
    assert calls[0].url.path == "/rest/api/2/issue/ENG-1/comment"
    assert json.loads(calls[0].content)["body"] == "h2. Title\n* *done* {{x}}"


async def test_setup_reports_statuses_missing_from_the_workflow(states):
    def handler(request):
        return httpx.Response(
            200, json=[{"statuses": [{"name": "To Do"}, {"name": "In Progress"}, {"name": "Done"}]}]
        )

    problems = await tracker(handler, states).setup()
    assert len(problems) == 1 and "'Canceled'" in problems[0]


def test_markdown_tables_become_wiki_tables():
    md = "| Type | Size |\n|---|---|\n| feature | S |"
    assert markdown_to_jira(md) == "|| Type || Size ||\n| feature | S |"


def test_adf_lists_and_breaks():
    doc = {
        "type": "doc",
        "content": [
            {
                "type": "bulletList",
                "content": [
                    {
                        "type": "listItem",
                        "content": [
                            {
                                "type": "paragraph",
                                "content": [
                                    {"type": "text", "text": "a"},
                                    {"type": "hardBreak"},
                                    {"type": "text", "text": "b"},
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
    }
    assert adf_to_text(doc) == "- a\nb\n"
