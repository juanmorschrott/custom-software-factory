# Custom Software Factory

[![CI](https://github.com/juanmorschrott/custom-software-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/juanmorschrott/custom-software-factory/actions/workflows/ci.yml)

A minimal, working AI software factory: tickets go in, pull requests with green CI come out.

Built on the [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview), it watches your issue tracker (**Linear** or **Jira Cloud**), lets AI agents triage and implement the work on **any GitHub repository**, and keeps humans in control of every decision that matters. Deliberately small: a proof of concept you can read in an afternoon.

## Principles

- **Deterministic orchestration.** Agents think and return structured results; only plain code moves tickets, commits, pushes and opens pull requests.
- **Humans approve.** Nothing is built without an explicit decision in the tracker, and nothing is merged without a human review.
- **CI is the verifier.** The agent's own checks are a first pass; a pull request reaches a human only when the repository's CI passes. When CI fails, the implementer gets the failed logs and fixes it.
- **Learns from the repository.** The factory's code knows nothing about the target's language; agents learn the project from the repository itself (`AGENTS.md`, `README`, the code). The image ships the toolchains for the [supported projects](docs/operations.md#supported-projects): Java 25, Python with uv, and Node.js LTS.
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
| Store | `factory/store.py` | Agent runs, failed ones included (cost, turns, output or error), and state transitions |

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
- **A supported stack**: the implementer runs the project's checks inside the factory container, which ships Java 25, Python with uv and Node.js LTS. See [supported projects](docs/operations.md#supported-projects).

Fittingly, those first two can be the factory's first two tickets.

### Trying an agent offline

`factory try` runs one agent against the target repository without touching the tracker or GitHub. The checkout is left in `.workspaces/` for inspection.

```bash
uv run factory try triage    --title "Add a health endpoint" --body "..."
docker compose run --rm orchestrator \
  factory try implement --title "Add a health endpoint"   # sandboxed: run it in the container
```

## Configuration

Everything lives in [`config.yaml`](config.yaml): the tracker and how factory states map to it, the target repository, CI behaviour, the sandbox, and each agent's model and limits. Secrets come from `.env`. The full reference is in [docs/operations.md](docs/operations.md#configuration).

## Security model

Agents read untrusted input (tickets, the target's code, CI logs), so the implementer is treated as potentially hostile, and no defence relies on the prompt:

- Every shell command runs in an **OS sandbox** (bubblewrap, via the Agent SDK): no view of the orchestrator or its tokens, network only to package registries, writes only to the checkout.
- A **guard hook** keeps file tools inside the checkout, and `.git` is read-only, so nothing planted there runs with the factory's privileges.
- **gitleaks scans every diff** before the factory pushes it.
- Secrets never reach the agent's environment or a checkout.

[docs/security.md](docs/security.md) has the threat model, how each layer works, and `scripts/sandbox_probe.py`, which attacks a live agent to verify them.

## Documentation

[Architecture](docs/architecture.md) · [Security](docs/security.md) · [Operations](docs/operations.md): design decisions, the security model in depth, configuration reference, supported projects, and troubleshooting.

## Development

```bash
uv sync
uv run pre-commit install              # the CI checks, on every commit
uv run pytest --cov                    # fakes and local git: no network, no tokens
uv run factory once -v                 # one polling cycle
```

CI runs on every push and pull request: ruff, `mypy --strict` and ty, complexity limits (ruff C90, xenon), dead-code detection (vulture), pytest with an 80% coverage gate, gitleaks over the full history, `pip-audit`, hadolint and an image build. Actions and base images are pinned by SHA and digest and kept current by Dependabot. Conventions for contributors, human or AI, are in [`AGENTS.md`](AGENTS.md).

Supporting a new tracker means implementing the seven methods of `TrackerAdapter` in `factory/trackers/base.py`.

## Roadmap

- [x] Orchestrator, Linear and Jira adapters
- [x] Triage agent that reads the target repository
- [x] Implementer agent: fresh checkout, checks, branch and pull request
- [x] Wait for CI, feed failed job logs back to the implementer
- [x] CI for the factory itself: lint, strict types, coverage gate, secret and dependency scans
- [ ] Reviewer agent
- [x] OS sandbox for the implementer's shell commands
- [ ] One disposable container per implementation
- [ ] Webhooks instead of polling
