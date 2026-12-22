# AGENTS.md

Guidance for AI agents (and humans) changing this repository.

## What this is

A minimal AI software factory in Python 3.12: a polling orchestrator moves tickets
(Linear or Jira) through triage, human approval, implementation, CI and review.
Agents run on the Claude Agent SDK. See docs/architecture.md.

## Rules

- **The orchestrator is deterministic.** Agents return structured results
  (pydantic models); only plain code moves tickets, commits, pushes and opens PRs.
  Never give an agent a tool that writes to the tracker or GitHub.
- **The tracker is the only durable state.** Anything the orchestrator must
  remember across restarts is read back from ticket state, labels or the factory's
  own comments (see `MARKER`, `PR_OPENED`, `CI_FIX` in `orchestrator.py`).
- **Secrets never reach agents.** Add any new credential to `SCRUBBED_ENV` in
  `factory/agents/runner.py`, and never write tokens to a checkout.
- **Tracker-agnostic core.** Tracker specifics live in `factory/trackers/` behind
  the `TrackerAdapter` protocol; the rest of the code uses `FactoryState`.
- Everything in the repository is in English.

## Layout

The modules of `factory/` are described in [docs/architecture.md](docs/architecture.md#components).
Besides them:

| Path | What |
|---|---|
| `tests/` | Fakes for trackers, agents and delivery; local git; no network |
| `scripts/sandbox_probe.py` | Attacks the sandbox with a live agent |
| `docker/` | Seccomp profile for the sandbox; Maven proxy bridge |
| `docs/` | Architecture, security, operations. Update them with the code |

## Checks

All of them run in CI (`.github/workflows/ci.yml`) and must pass:

```bash
uv sync
uv run ruff check . && uv run ruff format --check .
uv run mypy                 # strict
uv run ty check             # second type checker, tests included
uv run xenon --max-absolute B --max-modules A --max-average A factory scripts
uv run vulture              # dead code
uv run pytest --cov         # fails under 80% coverage
uv run pip-audit --skip-editable
```

`uv run pre-commit install` runs them on every commit, except pytest and pip-audit, and
adds gitleaks and hadolint.

## Conventions

- Fully typed (`mypy --strict`). Prefer pydantic models or dataclasses over raw
  dicts past the HTTP boundary.
- New behaviour comes with tests. Tests use the fakes in `tests/fakes.py` and never
  call real APIs or agents.
- `except Exception` only to keep the loop alive, to undo and re-raise, or to report an
  error in the CLI. When ruff asks for a `noqa: BLE001`, say why.
- Cyclomatic complexity of 10 at most per function (ruff C90, xenon): split a
  function rather than raise the limit.
- No dead code: vulture runs in CI. Delete what nothing reads.
- Keep it small: this is an MVP meant to be read in an afternoon.
