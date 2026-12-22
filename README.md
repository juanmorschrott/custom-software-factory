# Custom Software Factory

[![CI](https://github.com/juanmorschrott/custom-software-factory/actions/workflows/ci.yml/badge.svg)](https://github.com/juanmorschrott/custom-software-factory/actions/workflows/ci.yml)

A minimal, working AI software factory: tickets go in, pull requests with green CI come out.

Built on the [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview), it watches your issue tracker (**Linear** or **Jira Cloud**), lets AI agents triage and implement the work on a **GitHub repository**, and keeps humans in control of every decision that matters. Deliberately small: a proof of concept you can read in an afternoon.

## Principles

- **Deterministic orchestration.** Agents think and return structured results; only plain code moves tickets, commits, pushes and opens pull requests.
- **Humans approve.** Nothing is built without an explicit decision in the tracker, and nothing is merged without a human review.
- **CI is the verifier.** The agent's own checks are a first pass; a pull request reaches a human only when the repository's CI passes. When CI fails, the implementer gets the failed logs and fixes it.
- **Learns from the repository.** The factory's code knows nothing about the target's language; agents learn the project from the repository itself (`AGENTS.md`, `README`, the code). The image ships the toolchains of the [supported projects](docs/operations.md#supported-projects): Java, Python with uv and Node.js.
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
    TR & IM -. "read / edit" .-> W
    O -- "clone, push, open PR" --> G
    G -- "CI results and logs" --> O
    O --> DB
```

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
    InProgress --> InReview: CI green, or no fix left
    InProgress --> NeedsInfo: implementer blocked
    InReview --> Done: PR merged
    InReview --> NeedsApproval: PR closed unmerged
    Rejected --> [*]
    Done --> [*]
```

While a ticket is **In Progress** the factory owns its pull request: it waits for CI and, if a check fails, runs the implementer again on the same branch with the job logs. If CI is still red after `ci.max_fix_attempts` fixes, or a fix is blocked, the ticket goes to review anyway with the failing checks listed, and a human decides. A pull request merged or closed before review moves the ticket just the same.

Each state is a **workflow state** or a **label** of the tracker, as mapped in `config.yaml`. By default the human gates and the review are labels, so the team's workflow does not change.

## Quick start

Requirements: Docker, an Anthropic API key, a Linear or Jira Cloud account, and a GitHub repository [the factory can work on](docs/operations.md#supported-projects).

```bash
cp .env.example .env          # ANTHROPIC_API_KEY, tracker credentials, GITHUB_TOKEN
```

In `config.yaml`, set the tracker (`linear` or `jira`, team or project key, state names) and the target repository. Then check the tracker and start the factory:

```bash
docker compose run --rm orchestrator factory setup --fix   # validates states, creates missing labels
docker compose up -d --build
docker compose logs -f orchestrator
```

Then create a ticket with the `factory` label and [follow it](docs/operations.md#use-it).

## Security model

Agents read untrusted input (tickets, the target's code, CI logs), so the implementer is treated as potentially hostile, and no defence relies on the prompt:

- The implementer's shell commands run in an **OS sandbox**: no view of the orchestrator or its tokens, and network only to package registries.
- A **guard hook** keeps file tools inside the checkout, and `.git` is read-only.
- **gitleaks scans every diff** before the factory pushes it.
- The tracker, GitHub and database credentials never reach the agents.

## Documentation

| Document | Read it to |
|---|---|
| [Architecture](docs/architecture.md) | Find your way around the code, and why it is built this way |
| [Security](docs/security.md) | See the threat model, how each layer works and how to verify it |
| [Operations](docs/operations.md) | Use, configure and troubleshoot the factory; which projects it supports |
| [AGENTS.md](AGENTS.md) | Change this repository: rules, checks and conventions |

## Development

```bash
uv sync
uv run pre-commit install              # static checks on every commit
uv run pytest --cov                    # fakes and local git: no network, no tokens
uv run factory -v once                 # one polling cycle, with debug logs
```

CI runs every check in [`AGENTS.md`](AGENTS.md#checks), scans the git history for secrets, and builds the image. Actions are pinned by SHA and the `Dockerfile`'s images by digest.

Supporting a new tracker means implementing the seven methods of `TrackerAdapter` in `factory/trackers/base.py`.

## Roadmap

- [x] Orchestrator, Linear and Jira adapters
- [x] Triage agent that reads the target repository
- [x] Implementer agent: fresh checkout, checks, branch and pull request
- [x] Wait for CI, feed failed job logs back to the implementer
- [x] CI for the factory itself: lint, strict types, coverage gate, secret and dependency scans
- [x] OS sandbox for the implementer's shell commands
- [ ] Reviewer agent
- [ ] One disposable container per implementation
- [ ] Webhooks instead of polling
