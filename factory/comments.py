"""The comments the factory writes on tickets, and what it reads back from them."""

from __future__ import annotations

from factory.agents.triage import TriageResult
from factory.delivery import Implementation
from factory.github import CiStatus, PullRequest
from factory.models import Comment

# Every comment the factory writes carries this visible marker, so it can tell
# its own comments from human replies even when it posts with a person's API key.
# (Visible on purpose: Jira shows HTML comments as plain text.)
MARKER = "🏭 Software factory"

# Headings of factory comments the orchestrator reads back (the tracker is the
# only state that survives a restart).
PR_OPENED = "pull request opened"
CI_FIX = "CI fix attempt"


def human_replied_after_factory(comments: list[Comment]) -> bool:
    last_factory = max((i for i, c in enumerate(comments) if MARKER in c.body), default=None)
    if last_factory is None:
        return True
    return any(MARKER not in c.body for c in comments[last_factory + 1 :])


def ci_fix_attempts(comments: list[Comment]) -> int:
    """CI fixes since the factory last opened a pull request for this ticket."""
    opened = max(
        (i for i, c in enumerate(comments) if MARKER in c.body and PR_OPENED in c.body),
        default=-1,
    )
    return sum(1 for c in comments[opened + 1 :] if MARKER in c.body and CI_FIX in c.body)


def _checks(ci: CiStatus) -> str:
    return "\n".join(f"- ❌ [{check.name}]({check.url})" for check in ci.failed)


def render_spec(result: TriageResult) -> str:
    verdict = {
        "implement": "✅ **Recommendation: implement**",
        "reject": "⛔ **Recommendation: do not implement**",
    }[result.recommendation]
    criteria = "\n".join(f"- [ ] {c}" for c in result.acceptance_criteria) or "_none_"
    areas = ", ".join(result.affected_areas) or "_unknown_"
    return f"""## {MARKER} · triage

{verdict}: {result.rationale}

| Type | Size | Areas |
|---|---|---|
| {result.kind} | {result.size} | {areas} |

### Summary
{result.summary}

### Spec
{result.spec}

### Acceptance criteria
{criteria}

---
_A human decides: move it to **approved** to build it or **rejected** to drop it._"""


def render_questions(result: TriageResult) -> str:
    questions = "\n".join(f"{i}. {q}" for i, q in enumerate(result.questions, 1))
    return f"""## {MARKER} · triage: more information needed

{result.rationale}

{questions}

---
_Answer in a comment and the factory will triage the ticket again._"""


def render_pull_request(impl: Implementation) -> str:
    changes = "\n".join(f"- {c}" for c in impl.result.changes)
    return f"""## {MARKER} · {PR_OPENED}

[{impl.result.pr_title}]({impl.pr_url})

{impl.result.summary}

{changes}

---
_Waiting for CI. The ticket goes to review when it passes; if it fails, the
factory fixes it first._"""


def render_ready(pr: PullRequest, ci: CiStatus) -> str:
    verdict = (
        f"✅ CI passed ({ci.total} checks)"
        if ci.state == "success"
        else "⚠️ No CI checks ran on this pull request"
    )
    return f"""## {MARKER} · ready for review

{verdict}: [pull request #{pr.number}]({pr.url})

---
_A human reviews and merges. The ticket moves to done when the PR is merged._"""


def render_ci_fix(header: str, pr: PullRequest, ci: CiStatus, impl: Implementation) -> str:
    if impl.pr_url:
        outcome = f"Pushed a fix: {impl.result.summary}"
        footer = "_Waiting for CI again._"
    else:
        outcome = f"⚠️ No fix: {impl.result.blocked_reason or impl.result.summary}"
        footer = "_A human takes it from here: fix the pull request, or close it._"
    return f"""## {MARKER} · {header}

CI failed on `{pr.head_sha[:7]}` of [pull request #{pr.number}]({pr.url}):
{_checks(ci)}

{outcome}

---
{footer}"""


def render_ci_exhausted(pr: PullRequest, ci: CiStatus, attempts: int) -> str:
    return f"""## {MARKER} · CI still failing

After {attempts} fix attempts, CI still fails on [pull request #{pr.number}]({pr.url}):
{_checks(ci)}

---
_A human takes it from here: fix the pull request, or close it to send the
ticket back for approval._"""


def render_blocked(impl: Implementation) -> str:
    return f"""## {MARKER} · implementation blocked

{impl.result.blocked_reason or impl.result.summary}

---
_Clarify in a comment: the factory will triage the ticket again._"""
