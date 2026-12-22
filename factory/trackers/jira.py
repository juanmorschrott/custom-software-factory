"""Jira Cloud adapter (REST API).

Reads with API v3 (search must use /rest/api/3/search/jql: the old /search was
removed from Jira Cloud); descriptions and comments come as ADF and are turned
into plain text. Comments are posted with API v2, which takes wiki markup, after
converting the factory's Markdown.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from factory.config import TrackerConfig
from factory.models import Comment, FactoryState, Ticket
from factory.trackers.mapping import StateMapping

FIELDS = ["summary", "description", "labels", "status", "reporter"]


class JiraError(RuntimeError):
    pass


class JiraTracker:
    name = "jira"

    def __init__(self, config: TrackerConfig, transport: httpx.AsyncBaseTransport | None = None):
        if config.jira is None:
            raise ValueError("tracker.jira is missing")
        self._cfg = config
        self._project = config.jira.project
        self._site = config.jira.url.rstrip("/")
        self._mapping = StateMapping(config.states)
        self._http = httpx.AsyncClient(
            base_url=self._site,
            auth=(config.jira.email, config.jira.api_token),
            headers={"Accept": "application/json"},
            timeout=20,
            transport=transport,
        )

    # --- reading -------------------------------------------------------------

    async def poll(self) -> list[Ticket]:
        jql = (
            f'project = "{self._project}" AND labels = "{self._cfg.trigger_label}" '
            "AND statusCategory != Done ORDER BY created ASC"
        )
        data = await self._call(
            "POST", "/rest/api/3/search/jql", json={"jql": jql, "fields": FIELDS, "maxResults": 50}
        )
        return [self._to_ticket(issue) for issue in data.get("issues", [])]

    async def get(self, ticket_id: str) -> Ticket:
        data = await self._call(
            "GET", f"/rest/api/3/issue/{ticket_id}", params={"fields": ",".join(FIELDS)}
        )
        return self._to_ticket(data)

    async def comments(self, ticket_id: str) -> list[Comment]:
        data = await self._call(
            "GET",
            f"/rest/api/3/issue/{ticket_id}/comment",
            params={"orderBy": "created", "maxResults": 100},
        )
        return [
            Comment(
                author=(c.get("author") or {}).get("displayName", ""),
                body=adf_to_text(c.get("body")),
                created_at=c["created"],
            )
            for c in data.get("comments", [])
        ]

    # --- writing -------------------------------------------------------------

    async def comment(self, ticket_id: str, body: str) -> None:
        await self._call(
            "POST", f"/rest/api/2/issue/{ticket_id}/comment", json={"body": markdown_to_jira(body)}
        )

    async def transition(self, ticket_id: str, state: FactoryState) -> None:
        """Change the status, then the labels: they are separate calls in Jira.

        If the first one fails, the ticket keeps its labels and so its factory state.
        The other way round, it would lose `factory-approved` and look new.
        """
        target = self._mapping.target(state)
        if target.workflow_state:
            await self._set_status(ticket_id, target.workflow_state)

        label_ops = [{"remove": name} for name in sorted(target.remove_labels)]
        if target.add_label:
            label_ops.append({"add": target.add_label})
        if label_ops:
            await self._call(
                "PUT", f"/rest/api/3/issue/{ticket_id}", json={"update": {"labels": label_ops}}
            )

    async def _set_status(self, ticket_id: str, status: str) -> None:
        path = f"/rest/api/3/issue/{ticket_id}/transitions"
        transitions = (await self._call("GET", path)).get("transitions", [])
        wanted = status.casefold()
        match = [t for t in transitions if t["to"]["name"].casefold() == wanted]
        if match:
            await self._call("POST", path, json={"transition": {"id": match[0]["id"]}})
        elif (await self._status(ticket_id)).casefold() != wanted:
            available = [t["to"]["name"] for t in transitions]
            raise JiraError(
                f"{ticket_id}: no transition to '{status}' from its current status "
                f"(available: {available})"
            )

    async def _status(self, ticket_id: str) -> str:
        path = f"/rest/api/3/issue/{ticket_id}"
        data = await self._call("GET", path, params={"fields": "status"})
        name: str = data["fields"]["status"]["name"]
        return name

    # --- setup ---------------------------------------------------------------

    async def setup(self, fix: bool = False) -> list[str]:
        # Jira labels are free-form: nothing to create. Only statuses must exist.
        try:
            statuses = await self._call("GET", f"/rest/api/3/project/{self._project}/statuses")
        except JiraError as exc:
            return [f"project '{self._project}' not reachable: {exc}"]
        names = {s["name"].casefold() for issue_type in statuses for s in issue_type["statuses"]}
        return [
            f"status '{name}' not in project {self._project}'s workflow: add it, or map that "
            "factory state to a label in config.yaml"
            for name in self._mapping.workflow_states
            if name.casefold() not in names
        ]

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- helpers -------------------------------------------------------------

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        resp = await self._http.request(method, path, **kwargs)
        if resp.status_code >= 400:
            raise JiraError(f"{method} {path} -> {resp.status_code}: {resp.text[:300]}")
        return resp.json() if resp.content else None

    def _to_ticket(self, issue: dict[str, Any]) -> Ticket:
        fields = issue["fields"]
        labels = fields.get("labels") or []
        return Ticket(
            id=issue["key"],
            title=fields.get("summary", ""),
            description=adf_to_text(fields.get("description")),
            labels=labels,
            state=self._mapping.resolve((fields.get("status") or {}).get("name", ""), labels),
            url=f"{self._site}/browse/{issue['key']}",
            author=(fields.get("reporter") or {}).get("displayName", ""),
        )


_BLOCKS = {"paragraph", "heading", "listItem", "codeBlock", "blockquote", "tableRow", "rule"}


def adf_to_text(node: Any) -> str:
    """Flatten an Atlassian Document Format tree to readable plain text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    kind = node.get("type")
    if kind == "text":
        return str(node.get("text", ""))
    if kind == "hardBreak":
        return "\n"
    if kind in ("mention", "emoji"):
        return str((node.get("attrs") or {}).get("text", ""))
    inner = "".join(adf_to_text(child) for child in node.get("content", []))
    if kind == "listItem":
        return f"- {inner.strip()}\n"
    if kind in _BLOCKS:
        return inner.rstrip("\n") + "\n\n"
    return inner


_JIRA_MARKUP = [
    (r"^- \[ \] ", "* "),  # checklist -> bullet
    (r"^- ", "* "),
    (r"^\d+\. ", "# "),
    (r"\*\*(.+?)\*\*", r"*\1*"),  # bold
    (r"`([^`]+)`", r"{{\1}}"),  # inline code
]


def markdown_to_jira(text: str) -> str:
    """Convert the small Markdown subset the factory writes to Jira wiki markup."""
    out = []
    for raw in text.splitlines():
        if re.fullmatch(r"\|[\s\-:|]+\|", raw.strip()):
            continue  # table separator row
        line = raw
        if m := re.match(r"^(#{1,6})\s+(.*)", line):
            line = f"h{len(m.group(1))}. {m.group(2)}"
        for pattern, replacement in _JIRA_MARKUP:
            line = re.sub(pattern, replacement, line)
        out.append(line)
    # The first table row after a heading is the header: || a || b ||
    for i, line in enumerate(out):
        if line.startswith("|") and (i == 0 or not out[i - 1].startswith("|")):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            out[i] = "|| " + " || ".join(cells) + " ||"
    return "\n".join(out)
