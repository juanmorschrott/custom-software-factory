"""Git checkouts of the target repository.

- `snapshot()`: a read-only view of the base branch, refreshed before each triage.
- `for_ticket()`: a fresh clone on a new ticket branch for the implementer.
- `for_fix()`: a fresh clone of the existing ticket branch, to fix its CI.
- `publish()`: commit whatever the implementer changed, scan it for secrets, and
  push the branch.

The GitHub token is passed per command as an HTTP header, never written to the
checkout, so agents working inside it cannot read it from .git/config.
"""

from __future__ import annotations

import asyncio
import base64
import re
import shutil
from pathlib import Path

from factory.config import TargetConfig
from factory.secret_scan import Scanner, SecretInDiff, gitleaks

AUTHOR = ["-c", "user.name=Software Factory", "-c", "user.email=software-factory@users.noreply"]
# Agents edit the checkout and the factory then runs git in it, outside the
# sandbox. Never execute anything from the checkout: no hooks, no fsmonitor.
SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]


class GitError(RuntimeError):
    pass


def branch_name(ticket_id: str) -> str:
    """Deterministic branch per ticket. Linear links branches that contain the issue id."""
    return "factory/" + re.sub(r"[^a-z0-9]+", "-", ticket_id.lower()).strip("-")


class Workspace:
    def __init__(self, config: TargetConfig, url: str | None = None, scan: Scanner = gitleaks):
        self.repo = config.repo
        self.base_branch = config.base_branch
        self._token = config.github_token
        self._root = Path(config.workspaces).resolve()
        self._url = url or f"https://github.com/{config.repo}.git"
        self._scan = scan

    async def snapshot(self) -> Path:
        path = self._root / "base"
        if (path / ".git").exists():
            await self._git(path, "fetch", "--depth", "1", "origin", self.base_branch, auth=True)
            await self._git(path, "reset", "--hard", "FETCH_HEAD")
            await self._git(path, "clean", "-fdx")
        else:
            await self._clone(path)
        return path

    async def for_ticket(self, ticket_id: str) -> Path:
        path = await self._fresh_clone(ticket_id)
        await self._git(path, "checkout", "-b", branch_name(ticket_id))
        return path

    async def for_fix(self, ticket_id: str) -> Path:
        """The ticket branch as last pushed (by the factory or by a human)."""
        path = await self._fresh_clone(ticket_id)
        branch = branch_name(ticket_id)
        await self._git(
            path, "fetch", "--depth", "50", "origin",
            f"refs/heads/{branch}:refs/remotes/origin/{branch}",
            auth=True,
        )  # fmt: skip
        await self._git(path, "checkout", "-b", branch, f"origin/{branch}")
        return path

    async def publish(self, path: Path, ticket_id: str, message: str) -> bool:
        """Commit all changes and push the ticket branch.

        False if there is nothing new to push: compared with the remote ticket
        branch when fixing it, with the base branch otherwise. Raises SecretInDiff,
        and pushes nothing, if the new commits look like they contain a secret.
        """
        branch = branch_name(ticket_id)
        await self._git(path, "add", "-A")
        staged, _ = await self._run(path, "diff", "--cached", "--quiet")
        if staged == 1:  # exit code 1: there are staged changes
            await self._git(path, *AUTHOR, "commit", "-m", message)
        fixing, _ = await self._run(path, "rev-parse", "--verify", "--quiet", f"origin/{branch}")
        upstream = f"origin/{branch}" if fixing == 0 else f"origin/{self.base_branch}"
        ahead = await self._git(path, "rev-list", "--count", f"{upstream}..HEAD")
        if ahead.strip() == "0":
            return False
        if findings := await self._scan(await self._git(path, "diff", f"{upstream}..HEAD")):
            raise SecretInDiff(findings)
        await self._git(path, "push", "--force", "origin", f"HEAD:refs/heads/{branch}", auth=True)
        return True

    # --- helpers -------------------------------------------------------------

    async def _fresh_clone(self, ticket_id: str) -> Path:
        path = self._root / "tickets" / branch_name(ticket_id).removeprefix("factory/")
        shutil.rmtree(path, ignore_errors=True)
        await self._clone(path)
        return path

    async def _clone(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        await self._git(
            path.parent,
            "clone", "--depth", "1", "--single-branch", "--branch", self.base_branch,
            self._url, str(path),
            auth=True,
        )  # fmt: skip

    async def _git(self, cwd: Path, *args: str, auth: bool = False) -> str:
        code, out = await self._run(cwd, *args, auth=auth)
        if code != 0:
            raise GitError(f"git {args[0]} failed: {out.strip()[:500]}")
        return out

    async def _run(self, cwd: Path, *args: str, auth: bool = False) -> tuple[int, str]:
        prefix: list[str] = []
        if auth and self._token:
            basic = base64.b64encode(f"x-access-token:{self._token}".encode()).decode()
            prefix = ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}"]
        proc = await asyncio.create_subprocess_exec(
            "git", *SAFE, *prefix, *args,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )  # fmt: skip
        out, _ = await proc.communicate()
        return proc.returncode or 0, out.decode(errors="replace")
