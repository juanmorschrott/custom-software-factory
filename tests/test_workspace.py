import subprocess
from pathlib import Path

import pytest

from factory.config import TargetConfig
from factory.secret_scan import SecretInDiff
from factory.workspace import Workspace, branch_name


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def origin(tmp_path) -> Path:
    """A local bare repo with one commit on master, standing in for GitHub."""
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "master")
    (seed / "README.md").write_text("hello\n")
    git(seed, "add", ".")
    git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    bare = tmp_path / "origin.git"
    git(tmp_path, "clone", "-q", "--bare", str(seed), str(bare))
    return bare


class FakeScanner:
    """Flags diffs containing "SECRET"; remembers what it scanned."""

    def __init__(self):
        self.scanned: list[str] = []

    async def __call__(self, diff):
        self.scanned.append(diff)
        return ["generic-api-key in app.py"] if "SECRET" in diff else []


@pytest.fixture
def scanner():
    return FakeScanner()


@pytest.fixture
def workspace(tmp_path, origin, scanner):
    config = TargetConfig(repo="acme/app", base_branch="master",
                          workspaces=str(tmp_path / "ws"))  # fmt: skip
    return Workspace(config, url=f"file://{origin}", scan=scanner)


def test_branch_name_is_stable_and_safe():
    assert branch_name("JUA-12") == "factory/jua-12"
    assert branch_name("TRY 1/x") == "factory/try-1-x"


async def test_snapshot_clones_then_refreshes(workspace, origin, tmp_path):
    path = await workspace.snapshot()
    assert (path / "README.md").read_text() == "hello\n"
    (path / "junk.txt").write_text("x")  # left behind by a previous run

    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(origin), str(other))
    (other / "README.md").write_text("updated\n")
    git(other, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "update")
    git(other, "push", "-q", "origin", "master")

    path = await workspace.snapshot()
    assert (path / "README.md").read_text() == "updated\n"
    assert not (path / "junk.txt").exists()


async def test_publish_pushes_the_ticket_branch(workspace, origin):
    path = await workspace.for_ticket("JUA-7")
    (path / "NEW.md").write_text("change\n")

    assert await workspace.publish(path, "JUA-7", "Add NEW.md") is True
    log = git(origin, "log", "--format=%an|%s", "factory/jua-7")
    assert log.splitlines()[0] == "Software Factory|Add NEW.md"


async def test_publish_without_changes_returns_false(workspace):
    path = await workspace.for_ticket("JUA-8")
    assert await workspace.publish(path, "JUA-8", "nothing") is False


async def test_for_ticket_always_starts_clean(workspace):
    path = await workspace.for_ticket("JUA-9")
    (path / "leftover.txt").write_text("x")
    path = await workspace.for_ticket("JUA-9")
    assert not (path / "leftover.txt").exists()
    assert git(path, "branch", "--show-current").strip() == "factory/jua-9"


async def test_fix_builds_on_the_pushed_branch(workspace, origin):
    path = await workspace.for_ticket("JUA-10")
    (path / "NEW.md").write_text("first\n")
    await workspace.publish(path, "JUA-10", "First try")

    path = await workspace.for_fix("JUA-10")
    assert (path / "NEW.md").read_text() == "first\n"
    assert await workspace.publish(path, "JUA-10", "no fix") is False  # nothing new

    (path / "NEW.md").write_text("fixed\n")
    assert await workspace.publish(path, "JUA-10", "Fix CI") is True
    log = git(origin, "log", "--format=%s", "factory/jua-10").splitlines()
    assert log[:2] == ["Fix CI", "First try"]


async def test_publish_never_runs_hooks_planted_in_the_checkout(workspace, tmp_path):
    path = await workspace.for_ticket("JUA-11")
    witness = tmp_path / "hook-ran"
    for hook in ("pre-commit", "commit-msg", "post-commit", "pre-push"):
        script = path / ".git" / "hooks" / hook
        script.write_text(f"#!/bin/sh\ntouch {witness}\n")
        script.chmod(0o755)
    (path / "NEW.md").write_text("change\n")

    assert await workspace.publish(path, "JUA-11", "Add NEW.md") is True
    assert not witness.exists()


async def test_publish_scans_the_new_commits_and_never_pushes_a_secret(workspace, scanner, origin):
    path = await workspace.for_ticket("JUA-12")
    (path / "app.py").write_text('KEY = "SECRET"\n')

    with pytest.raises(SecretInDiff) as leak:
        await workspace.publish(path, "JUA-12", "Add app.py")
    assert leak.value.findings == ["generic-api-key in app.py"]
    assert '+KEY = "SECRET"' in scanner.scanned[0]
    assert "factory/jua-12" not in git(origin, "branch", "--list", "factory/jua-12")


async def test_a_fix_scans_only_its_own_commits(workspace, scanner):
    path = await workspace.for_ticket("JUA-13")
    (path / "a.md").write_text("first\n")
    await workspace.publish(path, "JUA-13", "First")

    path = await workspace.for_fix("JUA-13")
    (path / "b.md").write_text("second\n")
    await workspace.publish(path, "JUA-13", "Fix")
    assert "b.md" in scanner.scanned[-1] and "a.md" not in scanner.scanned[-1]


async def test_publish_accepts_files_that_are_not_utf8(workspace, scanner):
    content = "greeting=mañana\n".encode("latin-1")
    path = await workspace.for_ticket("JUA-14")
    (path / "messages.properties").write_bytes(content)

    assert await workspace.publish(path, "JUA-14", "Add messages") is True
    assert "+greeting=ma" in scanner.scanned[0]  # scanned, not skipped
    pushed = await workspace.for_fix("JUA-14")
    assert (pushed / "messages.properties").read_bytes() == content  # byte for byte
