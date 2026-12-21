"""Shared plumbing for agents: guard rails and a structured-output run."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    ClaudeAgentOptions,
    HookContext,
    HookInput,
    HookJSONOutput,
    HookMatcher,
    ResultMessage,
    query,
)
from claude_agent_sdk.types import HookEvent
from pydantic import BaseModel

from factory.models import Comment
from factory.store import AgentRun

# Secrets the agent's process must not inherit. The Anthropic key stays: the
# agent itself needs it. See "Security model" in the README.
SCRUBBED_ENV = dict.fromkeys(
    ("LINEAR_API_KEY", "JIRA_API_TOKEN", "GITHUB_TOKEN", "DATABASE_URL", "GH_TOKEN"), ""
)

FILE_TOOLS = {"Read", "Write", "Edit", "Glob", "Grep", "NotebookEdit"}
FORBIDDEN_COMMANDS = re.compile(r"\bgit\s+(push|remote|config)\b|\bgh\s|\bcurl\b|\bwget\b")


def workspace_guard(root: Path) -> dict[HookEvent, list[HookMatcher]]:
    """PreToolUse hook: file tools stay inside `root`; no publishing from Bash.

    Committing, pushing and opening PRs are done by the orchestrator, not by agents.
    """
    root = root.resolve()

    async def guard(
        hook_input: HookInput, _tool_use_id: str | None, _ctx: HookContext
    ) -> HookJSONOutput:
        if hook_input["hook_event_name"] != "PreToolUse":
            return {}
        tool = hook_input["tool_name"]
        args: dict[str, Any] = hook_input["tool_input"] or {}
        reason = None
        if tool in FILE_TOOLS:
            for key in ("file_path", "path", "notebook_path"):
                if args.get(key) and not _inside(root, args[key]):
                    reason = f"{args[key]} is outside the workspace {root}"
            pattern = args.get("pattern", "")
            if tool == "Glob" and (pattern.startswith("/") or ".." in pattern):
                reason = "glob patterns must be relative to the workspace"
        elif tool == "Bash" and FORBIDDEN_COMMANDS.search(args.get("command", "")):
            reason = "network and publishing commands are not allowed: the factory publishes"
        if reason is None:
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }

    return {"PreToolUse": [HookMatcher(matcher=None, hooks=[guard])]}


def _inside(root: Path, raw: str) -> bool:
    path = Path(raw)
    path = (path if path.is_absolute() else root / path).resolve()
    return path == root or root in path.parents


async def run_structured[T: BaseModel](
    *, agent: str, tracker: str, ticket_id: str, prompt: str, schema: type[T],
    options: ClaudeAgentOptions,
) -> tuple[T, AgentRun]:  # fmt: skip
    """Run an agent whose final answer must match `schema`."""
    options.output_format = {"type": "json_schema", "schema": schema.model_json_schema()}
    options.env = {**SCRUBBED_ENV, **options.env}
    options.setting_sources = []  # never load settings or hooks from the target repo

    result: ResultMessage | None = None
    async for message in query(prompt=prompt, options=options):
        if isinstance(message, ResultMessage):
            result = message

    run = AgentRun(tracker=tracker, ticket_id=ticket_id, agent=agent, ok=False)
    if result is not None:
        run.cost_usd = result.total_cost_usd
        run.num_turns = result.num_turns
        run.duration_ms = result.duration_ms
    if result is None or result.is_error or result.structured_output is None:
        detail = (result.errors or result.result or result.subtype) if result else "no result"
        raise RuntimeError(f"{agent} agent failed: {detail}")

    output = result.structured_output
    if isinstance(output, str):
        output = json.loads(output)
    parsed = schema.model_validate(output)
    run.ok = True
    run.output = parsed.model_dump()
    return parsed, run


def format_thread(comments: list[Comment]) -> str:
    return (
        "\n\n".join(f"**{c.author}** ({c.created_at:%Y-%m-%d %H:%M}):\n{c.body}" for c in comments)
        or "_no comments_"
    )
