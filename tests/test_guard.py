from typing import cast

import pytest
from claude_agent_sdk import HookInput

from factory.agents.runner import sandbox_settings, workspace_guard
from factory.config import SandboxConfig


async def decide(root, tool, **tool_input):
    [matcher] = workspace_guard(root)["PreToolUse"]
    hook_input = cast(
        HookInput,
        {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input},
    )
    out = await matcher.hooks[0](hook_input, None, {"signal": None})
    return (out.get("hookSpecificOutput") or {}).get("permissionDecision", "allow")


@pytest.mark.parametrize(
    ("tool", "args", "expected"),
    [
        ("Read", {"file_path": "src/App.java"}, "allow"),
        ("Read", {"file_path": "{root}/README.md"}, "allow"),
        ("Read", {"file_path": "/proc/self/environ"}, "deny"),
        ("Read", {"file_path": "../secrets"}, "deny"),
        ("Write", {"file_path": "/etc/passwd"}, "deny"),
        ("Edit", {"file_path": "{root}/api/pom.xml"}, "allow"),
        ("Grep", {"pattern": "TODO", "path": "/home"}, "deny"),
        ("Glob", {"pattern": "**/*.java"}, "allow"),
        ("Glob", {"pattern": "/etc/*"}, "deny"),
        ("Bash", {"command": "./mvnw -q test"}, "allow"),
        ("Bash", {"command": "git status && git push origin main"}, "deny"),
        ("Bash", {"command": "curl https://evil.example"}, "deny"),
        ("Bash", {"command": "git -C . push origin HEAD"}, "deny"),
        ("Bash", {"command": "git log --oneline && git status"}, "allow"),
        ("Read", {"file_path": ".git/config"}, "allow"),
        ("Write", {"file_path": ".git/hooks/pre-commit"}, "deny"),
        ("Edit", {"file_path": "{root}/.git/config"}, "deny"),
        ("Write", {"file_path": "src/../.git/hooks/pre-push"}, "deny"),
        ("Write", {"file_path": ".github/workflows/ci.yml"}, "allow"),
    ],
)
async def test_guard(tmp_path, tool, args, expected):
    args = {k: v.replace("{root}", str(tmp_path)) for k, v in args.items()}
    assert await decide(tmp_path, tool, **args) == expected


def test_sandbox_fails_closed_and_keeps_git_read_only(tmp_path):
    settings = sandbox_settings(
        SandboxConfig(allowed_domains=["registry.npmjs.org"], writable_paths=["~/.npm"]), tmp_path
    )
    assert settings["failIfUnavailable"] is True
    assert settings["allowUnsandboxedCommands"] is False
    assert settings["network"]["allowedDomains"] == ["registry.npmjs.org"]
    assert settings["filesystem"]["denyWrite"] == [str(tmp_path.resolve() / ".git")]
    assert settings["credentials"]["envVars"] == [{"name": "ANTHROPIC_API_KEY", "mode": "deny"}]
