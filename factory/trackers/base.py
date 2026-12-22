"""The contract every tracker adapter (Linear, Jira, ...) implements."""

from __future__ import annotations

from typing import Protocol

from factory.models import Comment, FactoryState, Ticket


class TrackerAdapter(Protocol):
    """What the factory needs from a ticket tracker. Nothing more.

    The orchestrator only talks to this interface; agents get tools built on
    top of it (see factory/agents/tracker_tools.py), never raw tracker access.
    """

    name: str

    async def poll(self) -> list[Ticket]:
        """Open tickets carrying the trigger label, with their FactoryState resolved."""
        ...

    async def get(self, ticket_id: str) -> Ticket: ...

    async def comments(self, ticket_id: str) -> list[Comment]: ...

    async def comment(self, ticket_id: str, body: str) -> None: ...

    async def transition(self, ticket_id: str, state: FactoryState) -> None:
        """Move the ticket to `state`, using the tracker's own vocabulary."""
        ...

    async def setup(self, fix: bool = False) -> list[str]:
        """Check the tracker matches config.yaml (team/project, states, labels).

        Returns one line per problem found; empty means ready. With fix=True,
        creates what can be created safely (labels), never workflow states.
        """
        ...

    async def aclose(self) -> None: ...
