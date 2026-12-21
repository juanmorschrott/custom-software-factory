"""In-memory tracker for dry runs (`factory try`): nothing leaves the machine."""

from __future__ import annotations

from factory.models import Comment, FactoryState, Ticket


class OfflineTracker:
    name = "offline"

    def __init__(self, *tickets: Ticket):
        self._tickets = {t.id: t for t in tickets}

    async def poll(self) -> list[Ticket]:
        return list(self._tickets.values())

    async def get(self, ticket_id: str) -> Ticket:
        return self._tickets[ticket_id]

    async def comments(self, ticket_id: str) -> list[Comment]:
        return []

    async def comment(self, ticket_id: str, body: str) -> None:
        print(body)

    async def transition(self, ticket_id: str, state: FactoryState) -> None:
        print(f"[{ticket_id} -> {state}]")

    async def setup(self, fix: bool = False) -> list[str]:
        return []

    async def aclose(self) -> None:
        pass
