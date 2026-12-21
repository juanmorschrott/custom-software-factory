"""Minimal GitHub client: open a pull request and follow its state."""

from __future__ import annotations

from typing import Literal

import httpx

PrState = Literal["open", "merged", "closed"]


class GitHubError(RuntimeError):
    pass


class GitHub:
    def __init__(self, repo: str, token: str, transport: httpx.AsyncBaseTransport | None = None):
        self.repo = repo
        self._owner = repo.split("/")[0]
        self._http = httpx.AsyncClient(
            base_url=f"https://api.github.com/repos/{repo}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=20,
            transport=transport,
        )

    async def open_pull_request(self, branch: str, base: str, title: str, body: str) -> str:
        """Open a PR for `branch`, or update the open one. Returns its URL."""
        existing = await self._find(branch, state="open")
        if existing:
            resp = await self._http.patch(
                f"/pulls/{existing['number']}", json={"title": title, "body": body}
            )
            self._check(resp)
            return existing["html_url"]
        resp = await self._http.post(
            "/pulls", json={"title": title, "head": branch, "base": base, "body": body}
        )
        self._check(resp)
        return resp.json()["html_url"]

    async def pull_request_state(self, branch: str) -> PrState | None:
        pr = await self._find(branch, state="all")
        if pr is None:
            return None
        if pr.get("merged_at"):
            return "merged"
        return pr["state"]

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _find(self, branch: str, state: str) -> dict | None:
        resp = await self._http.get(
            "/pulls", params={"head": f"{self._owner}:{branch}", "state": state, "per_page": 1}
        )
        self._check(resp)
        pulls = resp.json()
        return pulls[0] if pulls else None

    @staticmethod
    def _check(resp: httpx.Response) -> None:
        if resp.status_code >= 400:
            raise GitHubError(
                f"GitHub {resp.request.method} {resp.request.url.path} -> "
                f"{resp.status_code}: {resp.text[:300]}"
            )
