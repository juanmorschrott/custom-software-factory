import json

import httpx

from factory.github import GitHub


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


async def test_pull_request_state():
    def respond(pulls):
        return client(lambda r: httpx.Response(200, json=pulls))

    assert await respond([]).pull_request_state("b") is None
    assert await respond([{"state": "open"}]).pull_request_state("b") == "open"
    merged = [{"state": "closed", "merged_at": "2026-12-21T10:00:00Z"}]
    assert await respond(merged).pull_request_state("b") == "merged"
    assert (
        await respond([{"state": "closed", "merged_at": None}]).pull_request_state("b") == "closed"
    )
