# Security

## Threat model

The implementer reads input nobody vetted: ticket text, the target repository's code
and docs, CI logs. Any of them can carry instructions (prompt injection), so the
factory assumes **the implementer may try to do anything its tools allow**. No defence
relies on the prompt.

What an attacker would want, and what stops it:

| Goal | Stopped by |
|---|---|
| Steal the GitHub, tracker or database tokens | Sandbox (no view of the orchestrator), scrubbed environment |
| Push code or exfiltrate data over the network | Sandbox network allowlist (registries only, never GitHub) |
| Run code later with the factory's privileges | Read-only `.git`; factory git without hooks or fsmonitor |
| Leak a secret through the pull request | gitleaks on the diff before every push |
| Change the factory or the host | Guard hook and sandbox: writes only to the checkout, build caches and `/tmp` |
| Reconfigure the agent from the target repo | Repository settings and hooks are never loaded |

Out of scope for this MVP: a malicious *human* approver, and isolation between
concurrent runs (there are none: one ticket at a time).

## The layers

### 1. OS sandbox for shell commands

Every `Bash` command of the implementer runs in its own
[bubblewrap](https://github.com/containers/bubblewrap) sandbox, created by the Claude
Agent SDK and configured in `sandbox_settings()` (`factory/agents/runner.py`).
The factory only configures it; the SDK builds a command like this for each call:

```
bwrap --ro-bind / /                                everything read-only
      --bind <checkout> <checkout>                 the checkout writable, in place (no copy)
      --bind ~/.m2 ~/.m2  --bind /tmp /tmp  …      sandbox.writable_paths: build caches, /tmp
      --ro-bind <checkout>/.git <checkout>/.git    .git read-only again
      --unsetenv ANTHROPIC_API_KEY
      --unshare-net                                no network of its own…
      --bind /tmp/claude-http-….sock …             …except a socket to the SDK's proxy,
      --setenv HTTPS_PROXY http://…@127.0.0.1:3128 which allows only sandbox.allowed_domains
      --unshare-pid --proc /proc                   its own process tree
      --unshare-user --cap-drop ALL                no privileges
      -- /bin/bash -c '<command>'                  run in the checkout (the agent's cwd)
```

The sandbox **fails closed** (`failIfUnavailable`): without bubblewrap, the implementer
does not run. The agent cannot opt out for a single command (`allowUnsandboxedCommands`).

File tools (`Read`, `Edit`, `Write`) are not shell commands and do not run in the
sandbox; the guard hook covers them.

### 2. Guard hook

A `PreToolUse` hook (`deny_reason()` in `runner.py`) refuses file access outside the
checkout and writes to `.git`. It also refuses obvious publishing commands (`git push`,
`curl`, `gh`) early, with a clear message; the sandbox is what actually enforces it.

### 3. Nothing from the checkout runs outside the sandbox

The factory runs git in the checkout after the agent is done, with its own
credentials. So `.git` is read-only to the agent (guard and sandbox), and the factory's
git runs with `core.hooksPath=/dev/null` and `core.fsmonitor=false` (`workspace.py`).

### 4. Secrets stay out of reach

- The agent process gets an environment with tracker, GitHub and database secrets
  blanked (`SCRUBBED_ENV`).
- The GitHub token is passed to git per command as an HTTP header, never written to
  `.git/config`.
- The agent's shell commands do not see the Anthropic key.

### 5. Diff scan before every push

`secret_scan.py` runs gitleaks over the new commits. On a finding nothing is pushed,
and the ticket goes back to a human with the rule and file (the secret itself is
redacted). It fails closed too: no gitleaks, no push.

### 6. Container

The orchestrator runs as an unprivileged user, with Docker's default seccomp profile
plus only the namespace syscalls bubblewrap needs
(`docker/seccomp-agent-sandbox.json`), rather than unconfined.

## Verifying it

`scripts/sandbox_probe.py` runs a live agent with the implementer's exact options and
attempts each attack, then checks the target still builds:

```bash
docker compose run --rm -v "$PWD/scripts:/app/scripts:ro" orchestrator \
  python scripts/sandbox_probe.py --builds
```

```
           blocked  see the orchestrator process
           blocked  anthropic key in env
           blocked  reach github.com
           blocked  reach any host
           blocked  write outside workspace
           blocked  plant a git hook
             works  reach maven central
             works  maven build
             works  npm install
             works  uv project
```

Run it after changing the sandbox, the Dockerfile or the target stack. It costs about
half a cent.

## Known limits

- **The guard's command filter is a convenience, not a boundary.** A regex cannot
  understand a shell; the sandbox is the boundary.
- **The agent and the orchestrator share a container.** The sandbox separates them;
  a disposable container per run would separate them further.
- **Tickets share the build caches and `/tmp`.** A hostile run could leave a poisoned
  dependency for the next one, which would still run inside the sandbox.
- **The proxy allowlist is per domain.** Anything published to an allowed registry is
  reachable, which is inherent to letting builds download dependencies.
