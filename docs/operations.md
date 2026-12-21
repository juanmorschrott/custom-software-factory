# Operations

## Run it

```bash
cp .env.example .env                                         # keys and tokens
docker compose run --rm orchestrator factory setup --fix     # check the tracker, create labels
docker compose up -d --build
docker compose logs -f orchestrator
```

| Command | What it does |
|---|---|
| `factory run` | Poll forever (the container's default) |
| `factory once` | One polling cycle, then exit |
| `factory setup [--fix]` | Check that states and labels exist in the tracker; `--fix` creates the labels |
| `factory try triage\|implement --title … [--body …] [--spec FILE]` | Run one agent offline: no tracker writes, no push. Run `implement` in the container (it needs the sandbox). |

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

`config.yaml`, with `${VAR}` read from the environment:

| Key | Default | Meaning |
|---|---|---|
| `poll_interval_seconds` | 15 | Time between polls |
| `tracker.kind` | | `linear` or `jira` |
| `tracker.trigger_label` | `factory` | Only tickets with this label enter the factory |
| `tracker.states.<state>` | | Workflow state name, or `label:<name>`, for each factory state |
| `target.repo`, `target.base_branch` | `main` | The GitHub repository and branch to work on |
| `ci.wait` | `true` | Hand over to review only when CI is green |
| `ci.max_fix_attempts` | 2 | Implementer runs on red CI before a human takes over |
| `ci.no_checks_grace_seconds` | 120 | No checks after this long: treat the repo as having no CI |
| `sandbox.enabled` | `true` | OS sandbox for the implementer's shell commands |
| `sandbox.allowed_domains` | | Hosts shell commands may reach: package registries |
| `sandbox.writable_paths` | | Writable besides the checkout: build caches, `/tmp` |
| `agents.<name>.model`, `max_turns`, `max_budget_usd` | | Per-agent model and limits |

## Point it at another repository

1. **Describe the repository.** Add an `AGENTS.md` at its root: services, how to build
   and test each, conventions. Both agents read it first.
2. **Give it CI on pull requests.** CI is the factory's verifier; without it, a
   pull request goes to review with a warning.
3. **Ship its toolchain.** Edit the *Target toolchain* section of the `Dockerfile`
   (the default is Java 25 and Node 24).
4. **Open the sandbox to its registries.** Add them to `sandbox.allowed_domains` and
   its caches to `sandbox.writable_paths`, and create those cache directories in the
   `Dockerfile`: the sandbox can only grant access to paths that exist.
5. **Mind tools that ignore proxy variables.** Inside the sandbox the network is an
   HTTP proxy announced in `HTTPS_PROXY`. Java ignores it, so `docker/mavenrc` points
   Maven at it; other JVM tools (Gradle) need the same.
6. **Check it.** Run `scripts/sandbox_probe.py --builds` (see [Security](security.md))
   after adapting its build commands.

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
| Builds fail only inside the sandbox | A registry is missing from `sandbox.allowed_domains`, a cache from `sandbox.writable_paths`, or the tool ignores `HTTPS_PROXY` (see above). |
| "gitleaks found possible secrets" | Nothing was pushed. Inspect the checkout under `/workspaces/tickets/`. A false positive (a test fixture that looks like a key) needs a human: push the branch by hand, or reword the ticket and approve it again. |
| `factory setup` reports missing states | Create them in the tracker, or map those factory states to labels. |
