# Custom Software Factory

[![CI](https://github.com/juanmorschrott/custom-software-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/juanmorschrott/custom-software-factory/actions/workflows/ci.yml)

A minimal, working AI software factory: tickets go in, pull requests with green CI come out.

Built on the [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview), it watches your issue tracker (**Linear** or **Jira Cloud**), lets AI agents triage and implement the work on **any GitHub repository**, and keeps humans in control of every decision that matters. Deliberately small: a proof of concept you can read in an afternoon.

## Principles

- **Deterministic orchestration.** Agents think and return structured results; only plain code moves tickets, commits, pushes and opens pull requests.
- **Humans approve.** Nothing is built without an explicit decision in the tracker, and nothing is merged without a human review.
- **CI is the verifier.** The agent's own checks are a first pass; a pull request reaches a human only when the repository's CI passes. When CI fails, the implementer gets the failed logs and fixes it.
- **Stack-agnostic.** The factory knows nothing about the target's language. It learns the project from the repository itself (`AGENTS.md`, `README`, the code).
- **Least privilege.** Each agent gets only the tools it needs, confined to its own checkout.

## Architecture

```mermaid
flowchart LR
    T[("Linear / Jira")]
    G[("GitHub<br/>target repo")]
    subgraph factory["Factory (docker compose)"]
        O["Orchestrator<br/>polling loop + state machine"]
        TR["Triage agent<br/>read-only"]
        IM["Implementer agent<br/>edits + runs checks"]
        W["Workspaces<br/>git checkouts"]
        DB[("Postgres<br/>runs and transitions")]
    end

    O -- "poll, comment, transition" --> T
    O --> TR & IM
    TR -- "spec" --> O
    IM -- "result" --> O
    TR & IM --> W
    O -- "push branch, open PR" --> G
    G -- "CI results and logs" --> O
    W -- "clone" --> G
    O --> DB
```

| Component | Path | Responsibility |
|---|---|---|
| Orchestrator | `factory/orchestrator.py` | Polls the tracker, runs the state machine, retries with backoff |
| Agents | `factory/agents/` | Triage and implementer: Claude Agent SDK runs with JSON-schema output, turn and budget limits |
| Guard rails | `factory/agents/runner.py` | Confines file tools to the checkout, blocks publishing from the shell, scrubs secrets |
| Delivery | `factory/delivery.py`, `workspace.py`, `github.py` | Fresh checkout per ticket, commit and push, pull request, CI status and failed logs |
| Tracker adapters | `factory/trackers/` | `TrackerAdapter` protocol with Linear (GraphQL) and Jira Cloud (REST) implementations |
| Store | `factory/store.py` | Agent runs (cost, turns, output) and state transitions |

## Ticket lifecycle

Any ticket labelled `factory` enters the pipeline.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> New: label "factory"
    New --> NeedsInfo: triage, unclear
    New --> NeedsApproval: triage, spec ready
    NeedsInfo --> NeedsApproval: human replies, triage again
    NeedsApproval --> Approved: human
    NeedsApproval --> Rejected: human
    Approved --> InProgress: implementer starts
    InProgress --> InProgress: CI red, implementer fixes
    InProgress --> InReview: CI green
    InProgress --> NeedsInfo: implementer blocked
    InReview --> Done: PR merged
    InReview --> NeedsApproval: PR closed unmerged
    Rejected --> [*]
    Done --> [*]
```

While a ticket is **In Progress** the factory owns its pull request: it waits for CI and, if a check fails, runs the implementer again on the same branch with the job logs. After `ci.max_fix_attempts` red runs, or if the fix is blocked, the ticket goes to review anyway with the failing checks listed, and a human decides.

Each factory state lives in the tracker either as a **workflow state** (`"In Progress"`) or as a **label** (`"label:factory-approved"`). By default the human gates use labels and the work states reuse the team's existing workflow, so no workflow changes are needed.

## Quick start

Requirements: Docker, an Anthropic API key, a Linear or Jira Cloud account, and a GitHub repository to work on.

```bash
cp .env.example .env          # ANTHROPIC_API_KEY, tracker credentials, GITHUB_TOKEN
```

In `config.yaml`, set the tracker (`linear` or `jira`, team or project key, state names) and the target repository. Then check the tracker and start the factory:

```bash
docker compose run --rm orchestrator factory setup --fix   # validates states, creates missing labels
docker compose up -d --build
docker compose logs -f orchestrator
```

Create a ticket with the `factory` label. The triage agent reads the repository and posts a spec. Replace `factory-needs-approval` with `factory-approved`: the implementer opens a pull request, and the ticket moves to review once CI is green.

### Preparing a target repository

The factory works best on repositories that describe themselves:

- **`AGENTS.md`** at the root: services, how to build and test each one, conventions. Both agents read it first.
- **CI** on pull requests. It is the factory's verifier: it runs what the agent cannot run locally (for example Testcontainers integration tests), and its failures go back to the agent.
- **A toolchain in the image**: the implementer runs the project's checks inside the factory container. The `Dockerfile` ships Java 25 and Node 24; adjust the *Target toolchain* section for your stack.

Fittingly, those first two can be the factory's first two tickets.

### Trying an agent offline

`factory try` runs one agent against the target repository without touching the tracker or GitHub. The checkout is left in `.workspaces/` for inspection.

```bash
uv run factory try triage    --title "Add a health endpoint" --body "..."
uv run factory try implement --title "Add a health endpoint" --spec spec.md
```

## Configuration

```yaml
tracker:
  kind: linear                 # linear | jira
  trigger_label: factory
  states:
    needs_approval: "label:factory-needs-approval"
    approved: "label:factory-approved"
    in_progress: "In Progress"
    # ...
  linear:
    api_key: ${LINEAR_API_KEY}
    team: JUA

target:
  repo: juanmorschrott/api-rest
  base_branch: master
  github_token: ${GITHUB_TOKEN}

ci:
  wait: true                   # hand over to review only when CI is green
  max_fix_attempts: 2          # implementer retries on red CI

agents:
  triage:      { model: claude-sonnet-5-5, max_turns: 30, max_budget_usd: 1.00 }
  implementer: { model: claude-sonnet-5-5, max_turns: 80, max_budget_usd: 5.00 }
```

`${VAR}` values are read from the environment. See [`config.yaml`](config.yaml) for the full file.

## Security model

This is an MVP; the boundaries are explicit rather than airtight.

- **Triage** has read-only tools (`Read`, `Glob`, `Grep`) and read-only tracker tools.
- **Implementer** can edit files and run shell commands, but only inside its checkout. A `PreToolUse` hook denies file access outside it and blocks `git push`, `curl` and similar. This is a seatbelt, not a sandbox.
- Tracker, GitHub and database credentials are removed from the agents' environment, and the GitHub token is never written to a checkout. The Anthropic key stays, because the agent needs it.
- Settings and hooks from the target repository are never loaded.
- For untrusted tickets or repositories, run each implementation in its own disposable container with no credentials. That is the natural next step.

## Development

```bash
uv sync
uv run pre-commit install              # ruff, mypy, gitleaks, hadolint on every commit
uv run pytest --cov                    # fakes and local git: no network, no tokens
uv run factory once -v                 # one polling cycle
```

CI runs on every push and pull request: ruff, `mypy --strict`, pytest with an 80% coverage gate, gitleaks over the full history, `pip-audit`, hadolint and an image build. Actions and base images are pinned by SHA and digest and kept current by Dependabot. Conventions for contributors, human or AI, are in [`AGENTS.md`](AGENTS.md).

Supporting a new tracker means implementing the seven methods of `TrackerAdapter` in `factory/trackers/base.py`.

## Roadmap

- [x] Orchestrator, Linear and Jira adapters
- [x] Triage agent that reads the target repository
- [x] Implementer agent: fresh checkout, checks, branch and pull request
- [x] Wait for CI, feed failed job logs back to the implementer
- [x] CI for the factory itself: lint, strict types, coverage gate, secret and dependency scans
- [ ] Reviewer agent
- [ ] One disposable container per implementation
- [ ] Webhooks instead of polling
