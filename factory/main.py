"""Command line entry point.

factory run              poll the tracker forever (default)
factory once             a single polling cycle
factory setup [--fix]    check the tracker matches config.yaml (--fix creates labels)
factory try triage    --title ... [--body ...]
factory try implement --title ... [--body ...] [--spec FILE]
                         run one agent against the target repo, offline: no tracker
                         writes, no push, no PR. The checkout is left for inspection.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path

from factory.agents.implementer import run_implementer
from factory.agents.triage import TriageResult, run_triage
from factory.comments import render_spec
from factory.config import FactoryConfig, load_config
from factory.delivery import Delivery
from factory.github import GitHub
from factory.models import AgentRun, Comment, Ticket
from factory.orchestrator import Orchestrator, TriageFn
from factory.store import open_store
from factory.trackers import TrackerAdapter, build_tracker
from factory.trackers.offline import OfflineTracker
from factory.workspace import Workspace


def _triage_fn(config: FactoryConfig, tracker: TrackerAdapter, workspace: Workspace) -> TriageFn:
    async def triage(ticket: Ticket, comments: list[Comment]) -> tuple[TriageResult, AgentRun]:
        checkout = await workspace.snapshot()
        return await run_triage(
            tracker, config.agent("triage"), workspace.repo, checkout, ticket, comments
        )

    return triage


async def _run(once: bool) -> None:
    config = load_config()
    tracker = build_tracker(config.tracker)
    store = await open_store(config.database_url)
    workspace = Workspace(config.target)
    github = (
        GitHub(config.target.repo, config.target.github_token)
        if config.target.github_token
        else None
    )
    orchestrator = Orchestrator(
        tracker=tracker,
        store=store,
        triage=_triage_fn(config, tracker, workspace),
        delivery=Delivery(
            workspace,
            github,
            config.agent("implementer"),
            tracker.name,
            ci=config.ci,
            sandbox=config.sandbox,
        ),
        poll_interval=config.poll_interval_seconds,
        max_ci_fixes=config.ci.max_fix_attempts,
    )
    try:
        await (orchestrator.tick() if once else orchestrator.run_forever())
    finally:
        await tracker.aclose()
        await store.aclose()
        if github:
            await github.aclose()


async def _setup(fix: bool) -> int:
    config = load_config()
    tracker = build_tracker(config.tracker)
    try:
        problems = await tracker.setup(fix=fix)
    except Exception as exc:  # noqa: BLE001 - auth errors, wrong URL...: show them, not a traceback
        problems = [f"cannot reach {tracker.name}: {exc}"]
    finally:
        await tracker.aclose()
    for problem in problems:
        print(f"✗ {problem}")
    if not problems:
        print(f"✓ {tracker.name} is ready for the factory")
    return 1 if problems else 0


async def _try(agent: str, title: str, body: str, spec: str | None) -> None:
    config = load_config()
    workspace = Workspace(config.target)
    ticket = Ticket(id="TRY-1", title=title, description=body, labels=["factory"])
    tracker = OfflineTracker(ticket)

    if agent == "triage":
        checkout = await workspace.snapshot()
        triaged, run = await run_triage(
            tracker, config.agent("triage"), workspace.repo, checkout, ticket, []
        )
        print(render_spec(triaged) if triaged.recommendation != "needs_info" else triaged.questions)
    else:
        comments: list[Comment] = []
        if spec:
            body = await asyncio.to_thread(Path(spec).read_text)
            comments.append(Comment(author="factory", body=body, created_at=datetime.now(UTC)))
        checkout = await workspace.for_ticket(ticket.id)
        result, run = await run_implementer(
            config.agent("implementer"), config.sandbox, checkout, tracker.name, ticket, comments
        )
        print(json.dumps(result.model_dump(), indent=2))
        print(f"\nChanges left in {checkout} (git -C {checkout} diff)")
    print(f"\ncost: ${run.cost_usd or 0:.3f} · turns: {run.num_turns} · {run.duration_ms} ms")


def main() -> None:
    parser = argparse.ArgumentParser(prog="factory")
    parser.add_argument("-v", "--verbose", action="store_true")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("run")
    commands.add_parser("once")
    setup = commands.add_parser("setup")
    setup.add_argument("--fix", action="store_true", help="create missing labels")
    try_ = commands.add_parser("try")
    try_.add_argument("agent", choices=["triage", "implement"])
    try_.add_argument("--title", required=True)
    try_.add_argument("--body", default="")
    try_.add_argument("--spec", help="implement: file with the approved spec")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.command == "setup":
        raise SystemExit(asyncio.run(_setup(args.fix)))
    if args.command == "try":
        asyncio.run(_try(args.agent, args.title, args.body, args.spec))
        return
    asyncio.run(_run(once=args.command == "once"))


if __name__ == "__main__":
    main()
