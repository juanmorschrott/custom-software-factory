# Architecture

The factory is one Python process, the **orchestrator**, plus two **agents** it calls
when it needs judgement. Everything else is plain, deterministic code.

## Components

```mermaid
flowchart LR
    T[("Linear / Jira")]
    G[("GitHub<br/>target repo + CI")]
    subgraph container["Factory container"]
        O["Orchestrator<br/>state machine"]
        TR["Triage agent"]
        IM["Implementer agent"]
        W["Workspaces<br/>git checkouts"]
    end
    DB[("Postgres")]

    O <-- "poll, comment, move" --> T
    O -- "ticket + repo snapshot" --> TR
    O -- "approved spec + checkout" --> IM
    TR & IM -. "read / edit" .-> W
    O -- "clone, push, open PR" --> G
    G -- "check runs, job logs" --> O
    O -- "runs, transitions" --> DB
```

| Module | Role |
|---|---|
| `orchestrator.py` | Polling loop and state machine. Decides every transition and writes every comment. |
| `agents/triage.py` | Reads the ticket and a read-only snapshot of the repo; returns a spec, questions, or a rejection. |
| `agents/implementer.py` | Edits a fresh checkout and runs the project's checks; returns a summary. Also fixes red CI. |
| `agents/runner.py` | What all agents share: structured output, guard hook, sandbox settings, scrubbed environment. |
| `delivery.py` | Turns an implementation into a pull request, and reads its CI. |
| `workspace.py`, `secret_scan.py` | Git checkouts, commits and pushes; gitleaks before every push. |
| `github.py` | Pull requests, check runs and job logs (REST). |
| `trackers/` | `TrackerAdapter` protocol; Linear (GraphQL) and Jira Cloud (REST). |
| `store.py` | Postgres history: every agent run (with its cost) and every transition. |

## A ticket's journey

```mermaid
sequenceDiagram
    actor H as Human
    participant T as Tracker
    participant O as Orchestrator
    participant A as Agents
    participant G as GitHub

    H->>T: ticket labelled "factory"
    O->>T: poll
    O->>A: triage (repo snapshot)
    A-->>O: spec + acceptance criteria
    O->>T: comment spec, move to needs approval
    H->>T: approve
    O->>A: implement (fresh checkout)
    A-->>O: done + summary
    O->>G: scan diff, push branch, open PR
    loop until CI is green, at most ci.max_fix_attempts fixes
        O->>G: check runs
        G-->>O: red + job logs
        O->>A: fix, with the logs
        O->>G: push the fix
    end
    O->>T: ready for review
    H->>G: review and merge
    O->>T: done
```

The full state machine, including the paths for unclear tickets, blocked agents and
closed pull requests, is in the [README](../README.md#ticket-lifecycle).

## Where state lives

The **tracker is the only durable state**. On every poll the orchestrator rebuilds
what it needs from the ticket itself:

- **Factory state** comes from the ticket's workflow state or status label
  (`config.yaml`, `tracker.states`). A status label wins over the workflow state.
- **Conversation**: factory comments carry a visible marker (`🏭 Software factory`),
  so a human reply is any later comment without it.
- **CI fix attempts** are counted from the factory's `CI fix attempt` comments since its
  last `pull request opened` comment, so the count survives a restart.

Postgres is history only (costs, transitions). Wipe it and the factory carries on.

## Agents

Each agent is a Claude Agent SDK run with:

- **A JSON schema** for its final answer (`TriageResult`, `ImplementationResult`). The
  orchestrator acts on validated fields, never on free text.
- **A tool allowlist**: triage gets `Read`, `Glob`, `Grep` and read-only tracker tools;
  the implementer adds `Write`, `Edit` and a sandboxed `Bash`.
- **Turn and budget limits** per agent (`agents` in `config.yaml`).
- **No settings from the target repo** (`setting_sources=[]`): a repository cannot
  reconfigure the agent that works on it.

Agents never commit, push, comment or move tickets. If a run fails (no result, budget
spent, output that breaks the schema), it is still recorded with its cost, and the
orchestrator retries with backoff (3 attempts per process).

## Design decisions

| Decision | Why | Trade-off |
|---|---|---|
| Polling, not webhooks | No public endpoint needed; trivially restartable | Up to `poll_interval_seconds` of latency |
| One ticket at a time, agent runs awaited inline | Predictable, easy to follow in the logs | No parallelism; a long implementation delays other tickets |
| A fresh clone per ticket, not worktrees | Each run starts clean; nothing leaks between tickets | A clone per implementation (shallow, so cheap) |
| CI as the verifier | It runs everything, including what the agent cannot (Testcontainers) | A fix loop takes as long as CI |
| Tracker as the only durable state | Restart-safe without migrations or sync logic | State is spread over labels and comments |
