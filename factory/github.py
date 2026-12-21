"""Minimal GitHub client: open a pull request, follow its state and its CI."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import httpx

PrState = Literal["open", "merged", "closed"]
CiState = Literal["pending", "success", "failure", "none"]

# Check-run conclusions that mean "this check is red".
FAILED = {"failure", "timed_out", "cancelled", "action_required", "startup_failure", "stale"}
_TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


@dataclass
class PullRequest:
    number: int
    url: str
    state: PrState
    head_sha: str


@dataclass
class FailedCheck:
    name: str
    url: str
    log: str = ""


@dataclass
class CiStatus:
    state: CiState
    total: int = 0
    failed: list[FailedCheck] = field(default_factory=list)


class GitHubError(RuntimeError):
    pass


class GitHub:
    def __init__(self, repo: str, token: str, transport: httpx.AsyncBaseTransport | None = None):
        self.repo = repo
        self._owner = repo.split("/", maxsplit=1)[0]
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
            url: str = existing["html_url"]
            return url
        resp = await self._http.post(
            "/pulls", json={"title": title, "head": branch, "base": base, "body": body}
        )
        self._check(resp)
        created: str = resp.json()["html_url"]
        return created

    async def pull_request(self, branch: str) -> PullRequest | None:
        """The most recent PR for `branch`, whatever its state."""
        pr = await self._find(branch, state="all")
        if pr is None:
            return None
        state: PrState = "merged" if pr.get("merged_at") else pr["state"]
        return PullRequest(pr["number"], pr["html_url"], state, pr["head"]["sha"])

    async def ci_status(self, sha: str, no_checks_grace_seconds: int = 120) -> CiStatus:
        """Aggregate the check runs of a commit.

        A commit with no checks is "pending" for a grace period (CI may not have
        registered yet), then "none": the repository has no CI for it.
        """
        resp = await self._http.get(f"/commits/{sha}/check-runs", params={"per_page": 100})
        self._check(resp)
        runs = resp.json()["check_runs"]
        if not runs:
            age = datetime.now(UTC) - await self._commit_date(sha)
            state: CiState = "none" if age.total_seconds() > no_checks_grace_seconds else "pending"
            return CiStatus(state)
        if any(r["status"] != "completed" for r in runs):
            return CiStatus("pending", len(runs))
        failed = [await self._failed_check(run) for run in runs if run["conclusion"] in FAILED]
        return CiStatus("failure" if failed else "success", len(runs), failed)

    async def job_log(self, job_id: int, max_lines: int = 200, max_chars: int = 15_000) -> str:
        """The end of a GitHub Actions job log, up to its first error marker.

        Needs read access to Actions. Returns "" if the log is unavailable.
        """
        resp = await self._http.get(f"/actions/jobs/{job_id}/logs", follow_redirects=True)
        if resp.status_code >= 400:
            return ""
        return tail_log(resp.text, max_lines, max_chars)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _failed_check(self, run: dict[str, Any]) -> FailedCheck:
        """A red check with what explains it: the job log, or the check's own output."""
        log = ""
        if (run.get("app") or {}).get("slug") == "github-actions":
            log = await self.job_log(run["id"])  # an Actions check run id is its job id
        return FailedCheck(run["name"], run["html_url"], log or _check_output(run))

    async def _commit_date(self, sha: str) -> datetime:
        resp = await self._http.get(f"/commits/{sha}")
        self._check(resp)
        date = resp.json()["commit"]["committer"]["date"]
        return datetime.fromisoformat(date.replace("Z", "+00:00"))

    async def _find(self, branch: str, state: str) -> dict[str, Any] | None:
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


def tail_log(text: str, max_lines: int = 200, max_chars: int = 15_000) -> str:
    """Keep what explains a failure: the lines before the first `##[error]`.

    Drops timestamps, colour codes and the post-job cleanup after the error.
    """
    lines = [_ANSI.sub("", _TIMESTAMP.sub("", line)) for line in text.splitlines()]
    end = next((i + 1 for i, line in enumerate(lines) if line.startswith("##[error]")), len(lines))
    kept = "\n".join(lines[max(0, end - max_lines) : end])
    return kept[-max_chars:]


def _check_output(run: dict[str, Any]) -> str:
    output = run.get("output") or {}
    return "\n".join(
        p for p in (output.get("title"), output.get("summary"), output.get("text")) if p
    )
