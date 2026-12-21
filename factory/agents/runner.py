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
from claude_agent_sdk.types import HookEvent, SandboxSettings
from pydantic import BaseModel

from factory.config import SandboxConfig
from factory.models import Comment
from factory.store import AgentRun

# Secrets the agent's process must not inherit. The Anthropic key stays: the
# agent itself needs it. See "Security model" in the README.
SCRUBBED_ENV = dict.fromkeys(
    ("LINEAR_API_KEY", "JIRA_API_TOKEN", "GITHUB_TOKEN", "DATABASE_URL", "GH_TOKEN"), ""
)

# The agent itself needs this one, its shell commands do not.
SANDBOX_HIDDEN_ENV = ["ANTHROPIC_API_KEY"]


def sandbox_settings(config: SandboxConfig, checkout: Path) -> SandboxSettings:
    """Bubblewrap sandbox for Bash: fail closed, no escape hatch, allowlisted network.

    `.git` stays read-only: the factory runs git outside the sandbox, with its
    tokens, so a hook or config written by the agent would run there.
    """
    return {
        "enabled": config.enabled,
        "failIfUnavailable": True,  # never fall back to running commands unsandboxed
        "allowUnsandboxedCommands": False,  # the agent cannot opt out per command
        "autoAllowBashIfSandboxed": True,
        "network": {"allowedDomains": config.allowed_domains},
        "filesystem": {
            "allowWrite": config.writable_paths,
            "denyWrite": [str(checkout.resolve() / ".git")],
        },
        "credentials": {"envVars": [{"name": n, "mode": "deny"} for n in SANDBOX_HIDDEN_ENV]},
    }


FILE_TOOLS = {"Read", "Write", "Edit", "Glob", "Grep", "NotebookEdit"}
WRITE_TOOLS = {"Write", "Edit", "NotebookEdit"}
# A first, cheap line of defence: the sandbox is what actually enforces this.
# Matches git subcommands after options too (`git -C . push`).
FORBIDDEN_COMMANDS = re.compile(
    r"\bgit\b[^;&|\n]*?\s(push|remote|config)\b|\bgh\s|\bcurl\b|\bwget\b"
)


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
        reason = deny_reason(root, hook_input["tool_name"], hook_input["tool_input"] or {})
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


def deny_reason(root: Path, tool: str, args: dict[str, Any]) -> str | None:
    """Why the guard refuses this tool call, or None to let it run."""
    if tool in FILE_TOOLS:
        return _file_deny_reason(root, tool, args)
    if tool == "Bash" and FORBIDDEN_COMMANDS.search(args.get("command", "")):
        return "network and publishing commands are not allowed: the factory publishes"
    return None


def _file_deny_reason(root: Path, tool: str, args: dict[str, Any]) -> str | None:
    pattern = args.get("pattern", "")
    if tool == "Glob" and (pattern.startswith("/") or ".." in pattern):
        return "glob patterns must be relative to the workspace"
    for key in ("file_path", "path", "notebook_path"):
        if not args.get(key):
            continue
        path = _resolve(root, args[key])
        if not _within(path, root):
            return f"{args[key]} is outside the workspace {root}"
        if tool in WRITE_TOOLS and _within(path, root / ".git"):
            return "the .git directory is read-only: the factory commits"
    return None


def _resolve(root: Path, raw: str) -> Path:
    """The real path an agent's argument points at (relative to its checkout)."""
    path = Path(raw)
    return (path if path.is_absolute() else root / path).resolve()


def _within(path: Path, directory: Path) -> bool:
    return path == directory or directory in path.parents


class AgentFailed(RuntimeError):
    """An agent run that produced no usable result. Carries the run, cost included."""

    def __init__(self, run: AgentRun, detail: str):
        super().__init__(f"{run.agent} agent failed: {detail}")
        run.error = detail[:2000]
        self.run = run


async def run_structured[T: BaseModel](
    *, agent: str, tracker: str, ticket_id: str, prompt: str, schema: type[T],
    options: ClaudeAgentOptions,
) -> tuple[T, AgentRun]:  # fmt: skip
    """Run an agent whose final answer must match `schema`.

    Raises AgentFailed, which carries the run (cost included) so it can be recorded.
    """
    options.output_format = {"type": "json_schema", "schema": schema.model_json_schema()}
    options.env = {**SCRUBBED_ENV, **options.env}
    options.setting_sources = []  # never load settings or hooks from the target repo

    result = await _final_result(prompt, options)
    run = AgentRun(tracker=tracker, ticket_id=ticket_id, agent=agent, ok=False)
    if result is None:
        raise AgentFailed(run, "no result")
    run.cost_usd = result.total_cost_usd
    run.num_turns = result.num_turns
    run.duration_ms = result.duration_ms
    if result.is_error or result.structured_output is None:
        raise AgentFailed(run, str(result.errors or result.result or result.subtype))

    output = result.structured_output
    try:
        parsed = schema.model_validate(json.loads(output) if isinstance(output, str) else output)
    except ValueError as exc:  # ValidationError and JSONDecodeError are ValueErrors
        raise AgentFailed(run, f"output does not match {schema.__name__}: {exc}") from exc
    run.ok = True
    run.output = parsed.model_dump()
    return parsed, run


async def _final_result(prompt: str, options: ClaudeAgentOptions) -> ResultMessage | None:
    """Run the agent to the end and keep its final result message."""
    result = None
    async for message in query(prompt=prompt, options=options):
        if isinstance(message, ResultMessage):
            result = message
    return result


def format_thread(comments: list[Comment]) -> str:
    return (
        "\n\n".join(f"**{c.author}** ({c.created_at:%Y-%m-%d %H:%M}):\n{c.body}" for c in comments)
        or "_no comments_"
    )
