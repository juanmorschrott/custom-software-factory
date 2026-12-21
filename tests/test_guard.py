import pytest

from factory.agents.runner import workspace_guard


async def decide(root, tool, **tool_input):
    [matcher] = workspace_guard(root)["PreToolUse"]
    hook_input = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}
    out = await matcher.hooks[0](hook_input, None, None)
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
    ],
)
async def test_guard(tmp_path, tool, args, expected):
    args = {k: v.replace("{root}", str(tmp_path)) for k, v in args.items()}
    assert await decide(tmp_path, tool, **args) == expected
