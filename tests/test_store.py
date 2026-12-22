import psycopg
import pytest

from factory.models import AgentRun, FactoryState
from factory.store import PostgresStore

RUN = AgentRun(tracker="fake", ticket_id="1", agent="triage", ok=True, output={"a": 1})


class FakeConnection:
    def __init__(self):
        self.error: Exception | None = None
        self.executed: list[str] = []

    async def execute(self, sql, params=None):
        if self.error:
            raise self.error
        self.executed.append(sql.split("(")[0].strip())

    async def close(self):
        pass


@pytest.fixture
def connect(monkeypatch):
    """Make psycopg hand out the given connections (or errors) in order."""

    def install(*results):
        pending = list(results)

        async def fake(url, **_options):
            result = pending.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(psycopg.AsyncConnection, "connect", fake)

    return install


async def test_runs_and_transitions_are_recorded(connect):
    conn = FakeConnection()
    connect(conn)
    store = await PostgresStore.connect("postgresql://db")
    await store.record_run(RUN)
    await store.record_transition("fake", "1", FactoryState.NEW, FactoryState.APPROVED)
    assert conn.executed[1:] == ["INSERT INTO agent_runs", "INSERT INTO ticket_events"]


async def test_a_lost_connection_is_reopened_and_the_write_repeated(connect):
    lost, fresh = FakeConnection(), FakeConnection()
    connect(lost, fresh)
    store = await PostgresStore.connect("postgresql://db")
    lost.error = psycopg.OperationalError("the connection is closed")
    await store.record_run(RUN)
    assert fresh.executed[-1] == "INSERT INTO agent_runs"


async def test_a_database_that_is_down_is_logged_and_never_raised(connect, caplog):
    lost = FakeConnection()
    connect(lost, psycopg.OperationalError("connection refused"))
    store = await PostgresStore.connect("postgresql://db")
    lost.error = psycopg.OperationalError("the connection is closed")
    await store.record_run(RUN)
    assert "connection refused" in caplog.text
