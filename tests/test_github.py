import json
from datetime import UTC, datetime

import httpx

from factory.github import GitHub, tail_log


def client(handler):
    return GitHub("acme/app", "tok", transport=httpx.MockTransport(handler))


async def test_opens_a_new_pull_request():
    calls = []

    def handler(request):
        calls.append(request)
        assert request.headers["Authorization"] == "Bearer tok"
        if request.method == "GET":
            assert request.url.params["head"] == "acme:factory/jua-1"
            return httpx.Response(200, json=[])
        return httpx.Response(201, json={"html_url": "https://github.com/acme/app/pull/5"})

    url = await client(handler).open_pull_request("factory/jua-1", "master", "T", "B")
    assert url == "https://github.com/acme/app/pull/5"
    assert json.loads(calls[-1].content) == {
        "title": "T",
        "head": "factory/jua-1",
        "base": "master",
        "body": "B",
    }


async def test_updates_the_open_pull_request_instead_of_duplicating():
    calls = []

    def handler(request):
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(200, json=[{"number": 5, "html_url": "u5"}])
        return httpx.Response(200, json={})

    assert await client(handler).open_pull_request("factory/jua-1", "master", "T2", "B2") == "u5"
    assert calls[-1].method == "PATCH" and calls[-1].url.path.endswith("/pulls/5")


def pr(state="open", merged_at=None):
    return {
        "number": 5,
        "html_url": "u5",
        "state": state,
        "merged_at": merged_at,
        "head": {"sha": "abc123"},
    }


async def test_pull_request_state():
    def respond(pulls):
        return client(lambda r: httpx.Response(200, json=pulls))

    assert await respond([]).pull_request("b") is None
    opened = await respond([pr()]).pull_request("b")
    assert (opened.state, opened.head_sha, opened.number) == ("open", "abc123", 5)
    merged = await respond([pr("closed", "2026-12-21T10:00:00Z")]).pull_request("b")
    assert merged.state == "merged"
    assert (await respond([pr("closed")]).pull_request("b")).state == "closed"


def check(name, status="completed", conclusion="success", app="github-actions", id=1):
    return {
        "id": id,
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "html_url": f"https://ci/{id}",
        "app": {"slug": app},
        "output": {"title": "Lint", "summary": "2 errors"},
    }


def ci_client(runs, log="", committed="2020-01-01T00:00:00Z"):
    def handler(request):
        path = request.url.path
        if path.endswith("/check-runs"):
            return httpx.Response(200, json={"total_count": len(runs), "check_runs": runs})
        if path.endswith("/logs"):
            return httpx.Response(200, text=log)
        if "/commits/" in path:
            return httpx.Response(200, json={"commit": {"committer": {"date": committed}}})
        raise AssertionError(path)

    return client(handler)


async def test_ci_status_aggregates_check_runs():
    assert (
        await ci_client([check("a"), check("b", conclusion="skipped")]).ci_status("s")
    ).state == "success"
    assert (
        await ci_client([check("a"), check("b", status="in_progress", conclusion=None)]).ci_status(
            "s"
        )
    ).state == "pending"


async def test_ci_failure_carries_the_job_log_or_the_check_output():
    runs = [
        check("api", conclusion="failure", id=7),
        check("lint", conclusion="timed_out", app="other-ci", id=8),
        check("web"),
    ]
    status = await ci_client(runs, log="2026-12-21T09:37:02.01Z [ERROR] boom\n").ci_status("s")
    assert status.state == "failure" and status.total == 3
    assert [(f.name, f.log) for f in status.failed] == [
        ("api", "[ERROR] boom"),
        ("lint", "Lint\n2 errors"),
    ]


async def test_no_checks_is_pending_until_the_grace_period_ends():
    assert (await ci_client([]).ci_status("s", 120)).state == "none"
    now = datetime.now(UTC).isoformat()
    assert (await ci_client([], committed=now).ci_status("s", 120)).state == "pending"


def test_tail_log_stops_at_the_first_error_and_strips_noise():
    log = "\n".join(
        [f"2026-12-21T09:37:0{i}.0Z line {i}" for i in range(5)]
        + ["2026-12-21T09:37:05.0Z \x1b[31m##[error]Process completed with exit code 1.\x1b[0m"]
        + ["2026-12-21T09:37:06.0Z Post job cleanup."]
    )
    assert (
        tail_log(log, max_lines=3) == "line 3\nline 4\n##[error]Process completed with exit code 1."
    )
