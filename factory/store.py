"""Run history and state-change log. Postgres if configured, memory otherwise."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

import psycopg

from factory.models import FactoryState

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs (
    id           BIGSERIAL PRIMARY KEY,
    tracker      TEXT NOT NULL,
    ticket_id    TEXT NOT NULL,
    agent        TEXT NOT NULL,
    ok           BOOLEAN NOT NULL,
    cost_usd     NUMERIC(10, 4),
    num_turns    INTEGER,
    duration_ms  INTEGER,
    output       JSONB,
    error        TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ticket_events (
    id          BIGSERIAL PRIMARY KEY,
    tracker     TEXT NOT NULL,
    ticket_id   TEXT NOT NULL,
    from_state  TEXT NOT NULL,
    to_state    TEXT NOT NULL,
    note        TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


@dataclass
class AgentRun:
    tracker: str
    ticket_id: str
    agent: str
    ok: bool
    cost_usd: float | None = None
    num_turns: int | None = None
    duration_ms: int | None = None
    output: dict[str, Any] | None = None
    error: str | None = None


class Store(Protocol):
    async def record_run(self, run: AgentRun) -> None: ...

    async def record_transition(
        self, tracker: str, ticket_id: str, src: FactoryState, dst: FactoryState, note: str = ""
    ) -> None: ...

    async def aclose(self) -> None: ...


@dataclass
class MemoryStore:
    runs: list[AgentRun] = field(default_factory=list)
    transitions: list[tuple[str, str, FactoryState, FactoryState, str]] = field(
        default_factory=list
    )

    async def record_run(self, run: AgentRun) -> None:
        self.runs.append(run)

    async def record_transition(
        self, tracker: str, ticket_id: str, src: FactoryState, dst: FactoryState, note: str = ""
    ) -> None:
        self.transitions.append((tracker, ticket_id, src, dst, note))

    async def aclose(self) -> None:
        pass


class PostgresStore:
    def __init__(self, conn: psycopg.AsyncConnection[Any]):
        self._conn = conn

    @classmethod
    async def connect(cls, url: str) -> PostgresStore:
        conn = await psycopg.AsyncConnection.connect(url, autocommit=True)
        await conn.execute(SCHEMA)
        return cls(conn)

    async def record_run(self, run: AgentRun) -> None:
        await self._conn.execute(
            "INSERT INTO agent_runs (tracker, ticket_id, agent, ok, cost_usd, num_turns,"
            " duration_ms, output, error) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                run.tracker,
                run.ticket_id,
                run.agent,
                run.ok,
                run.cost_usd,
                run.num_turns,
                run.duration_ms,
                json.dumps(run.output) if run.output is not None else None,
                run.error,
            ),
        )

    async def record_transition(
        self, tracker: str, ticket_id: str, src: FactoryState, dst: FactoryState, note: str = ""
    ) -> None:
        await self._conn.execute(
            "INSERT INTO ticket_events (tracker, ticket_id, from_state, to_state, note)"
            " VALUES (%s, %s, %s, %s, %s)",
            (tracker, ticket_id, str(src), str(dst), note),
        )

    async def aclose(self) -> None:
        await self._conn.close()


async def open_store(database_url: str | None) -> Store:
    if not database_url:
        log.warning("DATABASE_URL not set: run history is kept in memory only")
        return MemoryStore()
    return await PostgresStore.connect(database_url)
