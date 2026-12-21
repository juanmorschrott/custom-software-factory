"""Scan what the factory is about to push for secrets (gitleaks).

Agents cannot read the factory's credentials, but anything that does end up in
a diff would reach the remote, possibly a public one, before any human review.
So the diff is scanned before every push, and nothing is pushed on a finding.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable

# Diff text -> findings ("<rule> in <file>"), empty when clean.
Scanner = Callable[[str], Awaitable[list[str]]]

GITLEAKS = ["gitleaks", "stdin", "--redact", "--no-banner", "--log-level", "error",
            "--report-format", "json", "--report-path", "-"]  # fmt: skip
_NEW_FILE = re.compile(r"^\+\+\+ b/(.+)$")


class SecretInDiff(RuntimeError):
    def __init__(self, findings: list[str]):
        super().__init__("possible secrets in the diff: " + "; ".join(findings))
        self.findings = findings


async def gitleaks(diff: str) -> list[str]:
    """Run gitleaks over a diff. Fails closed: an unusable scanner is an error."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *GITLEAKS,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("gitleaks is not installed: refusing to push unscanned") from exc
    out, err = await proc.communicate(diff.encode())
    if proc.returncode not in (0, 1):  # 1 means "leaks found"
        raise RuntimeError(f"gitleaks failed: {err.decode().strip()[:300]}")
    return [f"{f['RuleID']} in {file_at(diff, f['StartLine'])}" for f in json.loads(out or b"[]")]


def file_at(diff: str, line: int) -> str:
    """The file a (1-based) line of a unified diff belongs to."""
    current = "?"
    for text in diff.splitlines()[:line]:
        if match := _NEW_FILE.match(text):
            current = match.group(1)
    return current
