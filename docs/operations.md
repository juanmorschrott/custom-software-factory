# Operations

## Run it

The [README](../README.md#quick-start) has the first start. The commands:

| Command | What it does |
|---|---|
| `factory run` | Poll forever (the container's default) |
| `factory once` | One polling cycle, then exit |
| `factory setup [--fix]` | Check that the mapped states and labels exist in the tracker; `--fix` creates the labels (Linear) |
| `factory try triage\|implement --title … [--body …] [--spec FILE]` | Run one agent offline: no tracker writes, no push |

`factory try implement` needs the sandbox, so run it in the container. The checkout is left
for inspection in the `workspaces` volume (in `.workspaces/` when run outside it):

```bash
docker compose run --rm orchestrator factory try implement --title "Add a health endpoint"
```

### Credentials (`.env`)

| Variable | Needed for |
|---|---|
| `ANTHROPIC_API_KEY` | The agents |
| `GITHUB_TOKEN` | Fine-grained, target repo only: Contents and Pull requests read/write; Actions and Checks read (CI logs on private repos); Workflows read/write only if tickets may edit CI files |
| `LINEAR_API_KEY` or `JIRA_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` | The tracker set in `config.yaml` |

## Use it

1. Create a ticket with the `factory` label.
2. Within a poll interval, triage comments a spec, or questions. Answer questions in a
   comment and triage runs again.
3. Approve: swap `factory-needs-approval` for `factory-approved` (or reject: move the
   ticket to *Canceled*).
4. The implementer opens a pull request. The ticket stays *In Progress* while CI runs
   and the factory fixes red checks.
5. When CI is green the ticket gets `factory-in-review`. Review and merge; the ticket
   moves to *Done*. Closing the PR unmerged sends it back for approval.

## Configuration

`config.yaml`, with `${VAR}` read from the environment. Mind the spelling: unknown keys are
ignored, and the default applies.

| Key | Default | Meaning |
|---|---|---|
| `poll_interval_seconds` | 15 | Time between polls |
| `tracker.kind` | | `linear` or `jira` |
| `tracker.trigger_label` | `factory` | Only tickets with this label enter the factory |
| `tracker.states.<state>` | | Workflow state name, or `label:<name>`. Map every state in the example: a missing one only fails when a ticket gets there |
| `target.repo` | | The GitHub repository to work on, `owner/name` |
| `target.base_branch` | `main` | The branch pull requests go to |
| `target.github_token` | | See `GITHUB_TOKEN` above |
| `target.workspaces` | `.workspaces` | Where checkouts are kept |
| `ci.wait` | `true` | Hand over to review only when CI is green |
| `ci.max_fix_attempts` | 2 | Implementer runs on red CI before a human takes over |
| `ci.no_checks_grace_seconds` | 120 | No checks after this long: treat the repo as having no CI |
| `sandbox.enabled` | `true` | OS sandbox for the implementer's shell commands |
| `sandbox.allowed_domains` | | Hosts shell commands may reach: package registries |
| `sandbox.writable_paths` | | Writable besides the checkout: build caches, `/tmp` |
| `agents.<name>` | | For `triage` and `implementer`: `model` (`claude-sonnet-5-5`), `max_turns` (10), `max_budget_usd` (0.50) |

## Supported projects

The implementer builds and tests the target inside the factory image, so the image
defines what the factory can work on:

| Stack | In the image | Sandbox network | Notes |
|---|---|---|---|
| Java 25 | JDK 25 | Maven Central | Use the project's wrapper (`./mvnw`), which downloads Maven. `docker/mavenrc` points it at the sandbox proxy. |
| Python 3.12 | Python 3.12, uv | PyPI | Projects managed with uv. Its `requires-python` must accept 3.12: the sandbox cannot download other interpreters. |
| Node.js 26 LTS | Node.js, npm | npm registry | Typically the frontend of one of the above. |

A target repository also needs:

- **An `AGENTS.md`** at its root: services, how to build and test each, conventions.
  Both agents read it first.
- **CI on pull requests.** It is the factory's verifier, and the only place where
  tests that need Docker (Testcontainers) or a browser (Cypress) run.

Another stack means changing the *Target toolchain* section of the `Dockerfile`, its
registries in `sandbox.allowed_domains` and its caches in `sandbox.writable_paths`
(created in the `Dockerfile`: the sandbox can only grant paths that exist). Then run
`scripts/sandbox_probe.py --builds` (see [Security](security.md)).

## Costs and history

Every agent run, failed ones included, is in Postgres:

```bash
docker compose exec postgres psql -U factory -c "
  SELECT agent, count(*) AS runs, sum(cost_usd) AS usd,
         count(*) FILTER (WHERE NOT ok) AS failed
  FROM agent_runs GROUP BY agent;"
```

`ticket_events` holds every transition, with a note on why it happened.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Ticket stuck *In Progress* with no PR | The process stopped mid-implementation. Approve the ticket again. |
| Comment "failed 3 times on this ticket" | Repeated errors (API, git, budget). Check `docker compose logs orchestrator`, fix, restart the orchestrator. |
| Implementer fails with a sandbox error | bubblewrap cannot start: run in the container, with the seccomp profile from `docker-compose.yml`. |
| Builds fail only inside the sandbox | A registry is missing from `sandbox.allowed_domains`, a cache from `sandbox.writable_paths`, or the tool ignores `HTTPS_PROXY` (as Java does: see `docker/mavenrc`). |
| "gitleaks found possible secrets" | Nothing was pushed. Inspect the checkout under `/workspaces/tickets/`. A false positive (a test fixture that looks like a key) needs a human: push the branch by hand, or say in a comment how to avoid it and the ticket is triaged again. |
| `factory setup` reports missing states | Create them in the tracker, or map those factory states to labels. |
