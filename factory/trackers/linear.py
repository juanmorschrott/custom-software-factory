"""Linear adapter (GraphQL API).

Tickets are issues of one team carrying the trigger label. Ticket.id is the
human identifier (ENG-123); Linear's `issue(id:)` accepts it directly.
"""

from __future__ import annotations

from typing import Any

import httpx

from factory.config import TrackerConfig
from factory.models import Comment, FactoryState, Ticket
from factory.trackers.mapping import StateMapping, Target

ISSUE_FIELDS = """
fragment IssueFields on Issue {
  id identifier title description url
  creator { name }
  state { name }
  labels { nodes { id name } }
}
"""

POLL = (
    ISSUE_FIELDS
    + """
query Poll($team: String!, $label: String!) {
  issues(first: 50, filter: {
    team: { key: { eq: $team } }
    labels: { some: { name: { eq: $label } } }
    state: { type: { nin: ["completed", "canceled", "duplicate"] } }
  }) { nodes { ...IssueFields } }
}"""
)

GET = ISSUE_FIELDS + "query Get($id: String!) { issue(id: $id) { ...IssueFields } }"

COMMENTS = """
query Comments($id: String!) {
  issue(id: $id) { comments(first: 100) { nodes { body createdAt user { name } } } }
}"""

COMMENT = """
mutation Comment($issueId: String!, $body: String!) {
  commentCreate(input: { issueId: $issueId, body: $body }) { success }
}"""

TRANSITION_CONTEXT = """
query Ctx($id: String!, $names: [String!]!) {
  issue(id: $id) {
    id
    labels { nodes { id name } }
    team { id states { nodes { id name } } }
  }
  issueLabels(first: 100, filter: { name: { in: $names } }) {
    nodes { id name team { id } }
  }
}"""

UPDATE = """
mutation Update($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) { success }
}"""

TEAM = """
query Team($key: String!) {
  teams(filter: { key: { eq: $key } }) { nodes { id name states { nodes { name } } } }
}"""

LABELS = """
query Labels($names: [String!]!) {
  issueLabels(first: 100, filter: { name: { in: $names } }) { nodes { name team { id } } }
}"""

CREATE_LABEL = """
mutation CreateLabel($input: IssueLabelCreateInput!) {
  issueLabelCreate(input: $input) { success }
}"""


class LinearError(RuntimeError):
    pass


class LinearTracker:
    name = "linear"

    def __init__(self, config: TrackerConfig, transport: httpx.AsyncBaseTransport | None = None):
        if config.linear is None:
            raise ValueError("tracker.linear is missing")
        self._cfg = config
        self._team = config.linear.team
        self._mapping = StateMapping(config.states)
        key = config.linear.api_key
        # Personal API keys go as-is; OAuth access tokens as Bearer.
        auth = key if key.startswith("lin_api_") else f"Bearer {key}"
        self._http = httpx.AsyncClient(
            headers={"Authorization": auth, "Content-Type": "application/json"},
            timeout=20,
            transport=transport,
        )
        self._url = config.linear.api_url

    # --- reading -------------------------------------------------------------

    async def poll(self) -> list[Ticket]:
        data = await self._gql(POLL, team=self._team, label=self._cfg.trigger_label)
        return [self._to_ticket(node) for node in data["issues"]["nodes"]]

    async def get(self, ticket_id: str) -> Ticket:
        data = await self._gql(GET, id=ticket_id)
        if data["issue"] is None:
            raise LinearError(f"issue {ticket_id} not found")
        return self._to_ticket(data["issue"])

    async def comments(self, ticket_id: str) -> list[Comment]:
        data = await self._gql(COMMENTS, id=ticket_id)
        nodes = data["issue"]["comments"]["nodes"]
        comments = [
            Comment(
                author=(n.get("user") or {}).get("name", "integration"),
                body=n["body"],
                created_at=n["createdAt"],
            )
            for n in nodes
        ]
        return sorted(comments, key=lambda c: c.created_at)

    # --- writing -------------------------------------------------------------

    async def comment(self, ticket_id: str, body: str) -> None:
        issue = await self._raw_id(ticket_id)
        data = await self._gql(COMMENT, issueId=issue, body=body)
        if not data["commentCreate"]["success"]:
            raise LinearError(f"could not comment on {ticket_id}")

    async def transition(self, ticket_id: str, state: FactoryState) -> None:
        target = self._mapping.target(state)
        names = [self._cfg.trigger_label, *self._mapping.status_labels]
        ctx = await self._gql(TRANSITION_CONTEXT, id=ticket_id, names=names)
        issue = ctx["issue"]

        update: dict[str, Any] = {"labelIds": self._label_ids(issue, ctx["issueLabels"], target)}
        if target.workflow_state:
            update["stateId"] = self._state_id(issue["team"], target.workflow_state)
        data = await self._gql(UPDATE, id=issue["id"], input=update)
        if not data["issueUpdate"]["success"]:
            raise LinearError(f"could not move {ticket_id} to {state}")

    def _label_ids(self, issue: dict[str, Any], known: dict[str, Any], target: Target) -> list[str]:
        """The issue's labels after the move: status labels swapped, the rest kept."""
        labels = {n["name"]: n["id"] for n in issue["labels"]["nodes"]}
        for name in target.remove_labels:
            labels.pop(name, None)
        if target.add_label:
            usable = {n["name"]: n["id"] for n in _for_team(known["nodes"], issue["team"]["id"])}
            if target.add_label not in usable:
                raise LinearError(f"label '{target.add_label}' missing: run `factory setup --fix`")
            labels[target.add_label] = usable[target.add_label]
        return list(labels.values())

    def _state_id(self, team: dict[str, Any], name: str) -> str:
        states = {s["name"].casefold(): s["id"] for s in team["states"]["nodes"]}
        state_id: str | None = states.get(name.casefold())
        if state_id is None:
            raise LinearError(f"workflow state '{name}' does not exist in team {self._team}")
        return state_id

    # --- setup ---------------------------------------------------------------

    async def setup(self, fix: bool = False) -> list[str]:
        teams = (await self._gql(TEAM, key=self._team))["teams"]["nodes"]
        if not teams:
            return [f"team with key '{self._team}' not found (check tracker.linear.team)"]
        team = teams[0]
        return self._missing_states(team) + await self._missing_labels(team["id"], fix)

    def _missing_states(self, team: dict[str, Any]) -> list[str]:
        existing = {s["name"].casefold() for s in team["states"]["nodes"]}
        return [
            f"workflow state '{name}' missing in team {self._team}: create it in Linear "
            "or map that factory state to a label in config.yaml"
            for name in self._mapping.workflow_states
            if name.casefold() not in existing
        ]

    async def _missing_labels(self, team_id: str, fix: bool) -> list[str]:
        """Labels the factory needs that the team lacks; created instead when `fix`."""
        wanted = [self._cfg.trigger_label, *sorted(self._mapping.status_labels)]
        found = (await self._gql(LABELS, names=wanted))["issueLabels"]["nodes"]
        have = {n["name"] for n in _for_team(found, team_id)}
        missing = [name for name in wanted if name not in have]
        if not fix:
            return [f"label '{name}' missing (run with --fix to create it)" for name in missing]
        for name in missing:
            await self._gql(CREATE_LABEL, input={"name": name, "teamId": team_id})
        return []

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- helpers -------------------------------------------------------------

    async def _raw_id(self, ticket_id: str) -> str:
        data = await self._gql(GET, id=ticket_id)
        if data["issue"] is None:
            raise LinearError(f"issue {ticket_id} not found")
        raw_id: str = data["issue"]["id"]
        return raw_id

    async def _gql(self, query: str, **variables: Any) -> dict[str, Any]:
        resp = await self._http.post(self._url, json={"query": query, "variables": variables})
        if resp.status_code >= 400 and "errors" not in resp.text:
            resp.raise_for_status()
        body = resp.json()
        if body.get("errors"):
            raise LinearError("; ".join(e.get("message", str(e)) for e in body["errors"]))
        data: dict[str, Any] = body["data"]
        return data

    def _to_ticket(self, node: dict[str, Any]) -> Ticket:
        labels = [label["name"] for label in node["labels"]["nodes"]]
        return Ticket(
            id=node["identifier"],
            title=node["title"],
            description=node.get("description") or "",
            labels=labels,
            state=self._mapping.resolve(node["state"]["name"], labels),
            url=node.get("url", ""),
            author=(node.get("creator") or {}).get("name", ""),
        )


def _for_team(labels: list[dict[str, Any]], team_id: str) -> list[dict[str, Any]]:
    """Labels usable in the team: its own and the workspace-wide ones."""
    return [n for n in labels if n["team"] is None or n["team"]["id"] == team_id]
