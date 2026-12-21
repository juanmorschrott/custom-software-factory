from datetime import UTC, datetime

import pytest
from claude_agent_sdk import ClaudeAgentOptions, ResultMessage
from pydantic import BaseModel, ValidationError

from factory.agents.runner import SCRUBBED_ENV, format_thread, run_structured
from factory.models import Comment


class Answer(BaseModel):
    verdict: str


def result(**overrides):
    fields = {
        "subtype": "success",
        "duration_ms": 1200,
        "duration_api_ms": 1000,
        "is_error": False,
        "num_turns": 3,
        "session_id": "s",
        "total_cost_usd": 0.02,
        "structured_output": {"verdict": "ok"},
    }
    return ResultMessage(**(fields | overrides))


@pytest.fixture
def agent(monkeypatch):
    """Fake SDK query: yields the given messages and records the options it got."""
    seen = {}

    def install(*messages):
        async def fake_query(prompt, options):
            seen["options"] = options
            for message in messages:
                yield message

        monkeypatch.setattr("factory.agents.runner.query", fake_query)
        return seen

    return install


async def run(**options):
    return await run_structured(
        agent="triage", tracker="fake", ticket_id="1", prompt="p", schema=Answer,
        options=ClaudeAgentOptions(**options),
    )  # fmt: skip


async def test_structured_output_is_validated_and_recorded(agent):
    seen = agent(result())
    parsed, record = await run(env={"EXTRA": "1"})

    assert parsed == Answer(verdict="ok")
    assert record.ok and record.output == {"verdict": "ok"}
    assert (record.cost_usd, record.num_turns, record.duration_ms) == (0.02, 3, 1200)
    options = seen["options"]
    assert options.output_format["schema"] == Answer.model_json_schema()
    assert options.setting_sources == []
    assert options.env == {**SCRUBBED_ENV, "EXTRA": "1"}
    assert options.env["GITHUB_TOKEN"] == ""


async def test_json_string_output_is_parsed(agent):
    agent(result(structured_output='{"verdict": "ok"}'))
    parsed, _ = await run()
    assert parsed.verdict == "ok"


@pytest.mark.parametrize(
    ("messages", "detail"),
    [
        ((), "no result"),
        ((result(is_error=True, subtype="error_max_turns", structured_output=None),), "max_turns"),
        ((result(structured_output=None, result="I could not decide"),), "could not decide"),
    ],
)
async def test_failed_runs_raise(agent, messages, detail):
    agent(*messages)
    with pytest.raises(RuntimeError, match=detail):
        await run()


async def test_output_that_breaks_the_schema_raises(agent):
    agent(result(structured_output={"wrong": "field"}))
    with pytest.raises(ValidationError):
        await run()


def test_format_thread():
    when = datetime(2026, 12, 21, 10, 30, tzinfo=UTC)
    assert format_thread([]) == "_no comments_"
    assert format_thread([Comment(author="juan", body="hi", created_at=when)]) == (
        "**juan** (2026-12-21 10:30):\nhi"
    )
