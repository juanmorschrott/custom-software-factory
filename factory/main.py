"""Entry point.

factory setup [--fix]   check the tracker matches config.yaml (--fix creates labels)
factory once            run a single polling cycle
factory run             poll forever (default)
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import logging

from factory.agents.triage import run_triage
from factory.config import load_config
from factory.orchestrator import Orchestrator
from factory.store import open_store
from factory.trackers import build_tracker


async def _setup(fix: bool) -> int:
    config = load_config()
    tracker = build_tracker(config.tracker)
    try:
        problems = await tracker.setup(fix=fix)
    except Exception as exc:  # auth errors, wrong URL...: show them, not a traceback
        problems = [f"cannot reach {tracker.name}: {exc}"]
    finally:
        await tracker.aclose()
    for problem in problems:
        print(f"✗ {problem}")
    if not problems:
        print(f"✓ {tracker.name} is ready for the factory")
    return 1 if problems else 0


async def _main(mode: str) -> None:
    config = load_config()
    tracker = build_tracker(config.tracker)
    store = await open_store(config.database_url)
    orchestrator = Orchestrator(
        tracker=tracker,
        store=store,
        triage=functools.partial(run_triage, tracker, config.agent("triage")),
        poll_interval=config.poll_interval_seconds,
    )
    try:
        if mode == "once":
            await orchestrator.tick()
        else:
            await orchestrator.run_forever()
    finally:
        await tracker.aclose()
        await store.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(prog="factory")
    parser.add_argument("mode", choices=["run", "once", "setup"], nargs="?", default="run")
    parser.add_argument("--fix", action="store_true", help="setup: create missing labels")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.mode == "setup":
        raise SystemExit(asyncio.run(_setup(args.fix)))
    asyncio.run(_main(args.mode))


if __name__ == "__main__":
    main()
