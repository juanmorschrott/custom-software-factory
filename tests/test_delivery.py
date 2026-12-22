from pathlib import Path
from typing import cast

import pytest

from factory.config import AgentConfig, CiConfig
from factory.delivery import Delivery, PublishFailed, pr_title, render_failures
from factory.github import CiStatus, FailedCheck, GitHub, PullRequest
from factory.models import Ticket
from factory.secret_scan import SecretInDiff
from factory.workspace import GitError, Workspace
from tests.fakes import PR_URL, implementation

TICKET = Ticket(id="JUA-9", title="Add pagination", url="https://linear.app/x/JUA-9")


class FakeWorkspace:
    base_branch = "master"

    def __init__(self, changed=True, leak=None):
        self.changed = changed
        self.leak = leak
        self.calls: list[str] = []

    async def for_ticket(self, ticket_id):
        self.calls.append("for_ticket")
        return Path("/ws/new")

    async def for_fix(self, ticket_id):
        self.calls.append("for_fix")
        return Path("/ws/fix")

    async def publish(self, path, ticket_id, message):
        self.calls.append(f"publish {path}")
        if self.leak:
            raise SecretInDiff(self.leak)
        return self.changed


class FakeGitHub:
    def __init__(self):
        self.opened: list[dict] = []
        self.ci_calls: list[tuple[str, int]] = []

    async def open_pull_request(self, **kwargs):
        self.opened.append(kwargs)
        return PR_URL

    async def pull_request(self, branch):
        return PullRequest(1, PR_URL, "open", f"sha-of-{branch}")

    async def ci_status(self, sha, grace):
        self.ci_calls.append((sha, grace))
        return CiStatus("success", 5)


@pytest.fixture
def agent(monkeypatch):
    """Replace the implementer agent; records the CI failures it was given."""
    calls = []

    def install(status="done"):
        async def fake(config, sandbox, checkout, tracker_name, ticket, comments, ci_failures=None):
            calls.append((checkout, ci_failures))
            impl = implementation(status)
            return impl.result, impl.run

        monkeypatch.setattr("factory.delivery.run_implementer", fake)
        return calls

    return install


def delivery(workspace=None, github=None, ci=None, *, no_github=False):
    """A Delivery wired to fakes (duck-typed stand-ins for Workspace and GitHub)."""
    github = None if no_github else github or FakeGitHub()
    return Delivery(
        cast(Workspace, workspace or FakeWorkspace()),
        cast(GitHub | None, github),
        AgentConfig(),
        "linear",
        ci,
    )


async def test_implement_publishes_and_opens_a_pull_request(agent):
    calls = agent("done")
    workspace, github = FakeWorkspace(), FakeGitHub()
    impl = await delivery(workspace, github).implement(TICKET, [])

    assert impl.pr_url == PR_URL
    assert workspace.calls == ["for_ticket", "publish /ws/new"]
    assert calls == [(Path("/ws/new"), None)]
    [pr] = github.opened
    assert pr["branch"] == "factory/jua-9" and pr["base"] == "master"
    assert pr["title"] == "Add health endpoint (JUA-9)"
    assert "[JUA-9](https://linear.app/x/JUA-9)" in pr["body"]


async def test_blocked_agent_publishes_nothing(agent):
    agent("blocked")
    workspace = FakeWorkspace()
    impl = await delivery(workspace).implement(TICKET, [])
    assert impl.pr_url is None and workspace.calls == ["for_ticket"]


async def test_success_without_changes_is_blocked(agent):
    agent("done")
    impl = await delivery(FakeWorkspace(changed=False)).implement(TICKET, [])
    assert impl.pr_url is None and impl.result.status == "blocked"
    assert "changed no files" in impl.result.blocked_reason
    assert impl.run.output == impl.result.model_dump()  # the history says blocked too


async def test_a_secret_in_the_diff_blocks_the_delivery(agent):
    agent("done")
    github = FakeGitHub()
    impl = await delivery(FakeWorkspace(leak=["github-pat in app.py"]), github).implement(
        TICKET, []
    )
    assert impl.pr_url is None and impl.result.status == "blocked"
    assert "Nothing was pushed" in impl.result.blocked_reason
    assert "github-pat in app.py" in impl.result.blocked_reason
    assert impl.run.output == impl.result.model_dump()
    assert github.opened == []


async def test_publishing_needs_a_github_token(agent):
    agent("done")
    with pytest.raises(RuntimeError, match="github_token"):
        await delivery(no_github=True).implement(TICKET, [])


async def test_a_failed_push_keeps_the_paid_run(agent):
    agent("done")

    class NoPush(FakeWorkspace):
        async def publish(self, path, ticket_id, message):
            raise GitError("git push failed")

    with pytest.raises(PublishFailed, match="git push failed") as failed:
        await delivery(NoPush()).implement(TICKET, [])
    assert failed.value.run.agent == "implementer"
    assert "git push failed" in (failed.value.run.error or "")


async def test_fix_works_on_the_existing_branch_with_the_failures(agent):
    calls = agent("done")
    workspace = FakeWorkspace()
    failed = CiStatus("failure", 2, [FailedCheck("backend (api)", "https://ci/1", "BUILD FAILURE")])
    impl = await delivery(workspace).fix(TICKET, [], failed)

    assert impl.pr_url == PR_URL
    assert workspace.calls == ["for_fix", "publish /ws/fix"]
    [(_, failures)] = calls
    assert "### Failed check: backend (api)" in failures and "BUILD FAILURE" in failures


async def test_ci_status_follows_config():
    github = FakeGitHub()
    pr = await delivery(github=github).pull_request(TICKET)
    assert (
        await delivery(github=github, ci=CiConfig(no_checks_grace_seconds=7)).ci_status(pr)
    ).state == "success"
    assert github.ci_calls == [("sha-of-factory/jua-9", 7)]
    no_wait = delivery(github=github, ci=CiConfig(wait=False))
    assert (await no_wait.ci_status(pr)).state == "none"


async def test_without_github_there_is_no_pull_request():
    assert await delivery(no_github=True).pull_request(TICKET) is None


def test_render_failures_without_a_log():
    text = render_failures(CiStatus("failure", 1, [FailedCheck("lint", "u")]))
    assert "(no log)" in text


def test_pr_title_carries_the_ticket_id_once():
    plain = implementation().result
    tagged = plain.model_copy(update={"pr_title": "Paginate hotels (JUA-9)"})
    assert pr_title(TICKET, plain) == "Add health endpoint (JUA-9)"
    assert pr_title(TICKET, tagged) == "Paginate hotels (JUA-9)"
