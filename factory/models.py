"""Tracker-agnostic domain model shared by trackers, orchestrator and agents."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class FactoryState(StrEnum):
    """Lifecycle of a ticket inside the factory, in workflow order.

    NEW is implicit: a ticket with the trigger label and no mapped state yet.
    """

    NEW = "new"
    NEEDS_INFO = "needs_info"
    NEEDS_APPROVAL = "needs_approval"
    APPROVED = "approved"
    IN_PROGRESS = "in_progress"
    IN_REVIEW = "in_review"
    DONE = "done"
    REJECTED = "rejected"

    @property
    def is_terminal(self) -> bool:
        return self in (FactoryState.DONE, FactoryState.REJECTED)


class Comment(BaseModel):
    author: str
    body: str
    created_at: datetime


class Ticket(BaseModel):
    """A work item as the factory sees it, whatever tracker it came from."""

    id: str = Field(description="Tracker-native id (issue number, Jira key, Linear id)")
    title: str
    description: str = ""
    labels: list[str] = Field(default_factory=list)
    state: FactoryState = FactoryState.NEW
    url: str = ""
    author: str = ""


@dataclass
class AgentRun:
    """One paid run of an agent, as the history records it."""

    tracker: str
    ticket_id: str
    agent: str
    ok: bool
    cost_usd: float | None = None
    num_turns: int | None = None
    duration_ms: int | None = None
    output: dict[str, Any] | None = None
    error: str | None = None
