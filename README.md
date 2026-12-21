# Custom Software Factory

A minimal, working AI software factory: tickets go in, reviewed pull requests come out.

Built on the [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview), it watches your issue tracker (**Linear** or **Jira Cloud**), lets AI agents do the work and keeps humans in control of every decision that matters. Deliberately small: a proof of concept you can read in an afternoon.

## Principles

- **Deterministic orchestration.** Agents think and return structured results; only plain code moves tickets and posts comments.
- **Humans approve.** Nothing is built without an explicit human decision in the tracker.
- **Least privilege.** Each agent gets only the tools it needs. The triage agent can read tickets, nothing else.
- **Tracker-agnostic.** One small adapter interface; Linear and Jira are interchangeable through configuration.

## Architecture

```mermaid
flowchart LR
    T[("Linear / Jira")]
    subgraph factory["Factory (docker compose)"]
        O["Orchestrator<br/>polling loop + state machine"]
        A["Agents<br/>Claude Agent SDK"]
        M["Tracker tools<br/>in-process MCP, read-only"]
        DB[("Postgres<br/>runs and transitions")]
    end

    O -- "poll, comment, transition" --> T
    O -- "ticket" --> A
    A -- "structured result" --> O
    A --> M
    M -- "read" --> T
    O --> DB
```

| Component | Path | Responsibility |
|---|---|---|
| Orchestrator | `factory/orchestrator.py` | Polls the tracker, runs the state machine, retries with backoff |
| Agents | `factory/agents/` | Claude Agent SDK runs with a JSON-schema output, turn and budget limits |
| Tracker adapters | `factory/trackers/` | `TrackerAdapter` protocol with Linear (GraphQL) and Jira Cloud (REST) implementations |
| State mapping | `factory/trackers/mapping.py` | Maps factory states to workflow states or labels |
| Agent tools | `factory/tools/` | Read-only tracker tools exposed to agents as an in-process MCP server |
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
    Approved --> InProgress: implementer
    InProgress --> InReview: pull request
    InReview --> Done: human merges
    Rejected --> [*]
    Done --> [*]
```

Each factory state lives in the tracker either as a **workflow state** (`"In Progress"`) or as a **label** (`"label:factory-approved"`). By default, the human gates use labels and the work states reuse the team's existing workflow, so no workflow changes are needed to get started.

## Quick start

Requirements: Docker, an Anthropic API key, and a Linear or Jira Cloud account.

```bash
cp .env.example .env          # set ANTHROPIC_API_KEY and your tracker credentials
```

Edit `config.yaml`: set `tracker.kind` (`linear` or `jira`), your team or project key, and the names of your workflow states. Then check the tracker and start the factory:

```bash
docker compose run --rm orchestrator factory setup --fix   # validates states, creates missing labels
docker compose up -d --build
docker compose logs -f orchestrator
```

Create a ticket with the `factory` label. Within one polling interval the triage agent posts a spec (or clarifying questions) and the ticket waits for approval. Approve by replacing the `factory-needs-approval` label with `factory-approved`.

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
    team: ENG

agents:
  triage:
    model: claude-sonnet-5-5
    max_turns: 10
    max_budget_usd: 0.50
```

`${VAR}` values are read from the environment. See [`config.yaml`](config.yaml) for the full file.

## Development

```bash
uv sync
uv run pytest                          # tests use fake trackers and agents: no network, no tokens
uv run ruff check . && uv run ruff format .
uv run factory once -v                 # run a single polling cycle locally
```

Supporting a new tracker means implementing the seven methods of `TrackerAdapter` in `factory/trackers/base.py`.

## Roadmap

- [x] Orchestrator, triage agent, Linear and Jira adapters
- [ ] Target monorepo template: React web app, FastAPI API, conventions in `CLAUDE.md`
- [ ] Implementer agent: isolated container, branch, tests, pull request
- [ ] Reviewer agent
- [ ] Webhooks instead of polling
