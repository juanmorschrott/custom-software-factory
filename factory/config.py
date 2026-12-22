"""Load config.yaml, expanding ${VAR} from the environment.

Every model forbids extra keys: a misspelled one is an error, not a silent default.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from factory.models import FactoryState

_VAR = re.compile(r"\$\{([A-Z0-9_]+)\}")

AgentName = Literal["triage", "implementer"]


class LinearConfig(BaseModel, extra="forbid"):
    api_key: str
    team: str = Field(description="Team key, e.g. ENG (the prefix of ENG-123)")
    api_url: str = "https://api.linear.app/graphql"


class JiraConfig(BaseModel, extra="forbid"):
    url: str = Field(description="https://<your-site>.atlassian.net")
    email: str
    api_token: str
    project: str = Field(description="Project key, e.g. ENG")


class TrackerConfig(BaseModel, extra="forbid"):
    kind: Literal["linear", "jira"]
    trigger_label: str = "factory"
    # Factory state -> "Workflow State Name" or "label:<label name>" (see trackers/mapping.py)
    states: dict[FactoryState, str]
    linear: LinearConfig | None = None
    jira: JiraConfig | None = None

    @model_validator(mode="after")
    def _section_for_kind(self) -> TrackerConfig:
        if getattr(self, self.kind) is None:
            raise ValueError(f"tracker.kind is '{self.kind}' but tracker.{self.kind} is missing")
        return self

    @model_validator(mode="after")
    def _every_state_is_mapped(self) -> TrackerConfig:
        """Fail at startup, not when the first ticket gets to the state."""
        missing = [s for s in FactoryState if s not in self.states and s != FactoryState.NEW]
        if missing:
            raise ValueError(f"tracker.states is missing: {', '.join(missing)}")
        return self


class TargetConfig(BaseModel, extra="forbid"):
    """The repository the factory works on. Any stack: it describes itself in AGENTS.md."""

    repo: str = Field(description="GitHub owner/name, e.g. acme/api")
    base_branch: str = "main"
    github_token: str = Field(default="", description="Needed to push branches and open PRs")
    workspaces: str = Field(default=".workspaces", description="Where checkouts are kept")


class CiConfig(BaseModel, extra="forbid"):
    """How the factory treats the pull request's CI before a human reviews it."""

    wait: bool = Field(default=True, description="Hand over to review only when CI is green")
    max_fix_attempts: int = Field(default=2, description="Implementer retries on red CI")
    no_checks_grace_seconds: int = Field(
        default=120, description="With no checks after this long, assume the repo has no CI"
    )


class SandboxConfig(BaseModel, extra="forbid"):
    """OS-level sandbox (bubblewrap) for the implementer's shell commands.

    Commands see their own process tree, no credentials, and only the listed
    hosts: package registries, never GitHub. The factory pushes, not the agent.
    """

    enabled: bool = True
    allowed_domains: list[str] = Field(
        default_factory=list, description="Hosts shell commands may reach, e.g. registries"
    )
    writable_paths: list[str] = Field(
        default_factory=list, description="Writable besides the checkout, e.g. ~/.m2 caches"
    )


class AgentConfig(BaseModel, extra="forbid"):
    model: str = "claude-sonnet-5-5"
    max_turns: int = 10
    max_budget_usd: float = 0.5


# hide_input_in_errors: the input holds credentials, and errors end up in the logs.
class FactoryConfig(BaseModel, extra="forbid", hide_input_in_errors=True):
    poll_interval_seconds: int = 15
    tracker: TrackerConfig
    target: TargetConfig
    ci: CiConfig = Field(default_factory=CiConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    agents: dict[AgentName, AgentConfig] = Field(default_factory=dict)
    database_url: str | None = None

    def agent(self, name: AgentName) -> AgentConfig:
        return self.agents.get(name, AgentConfig())


def _expand(value: object) -> object:
    if isinstance(value, str):
        return _VAR.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


def load_config(path: str | Path | None = None) -> FactoryConfig:
    path = Path(path or os.environ.get("FACTORY_CONFIG", "config.yaml"))
    data = _expand(yaml.safe_load(path.read_text()))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a YAML mapping")
    tracker = data.get("tracker") or {}
    for kind in ("linear", "jira"):
        if tracker.get("kind") != kind:
            tracker.pop(kind, None)
    data.setdefault("database_url", os.environ.get("DATABASE_URL"))
    target = data.get("target") or {}
    if not target.get("workspaces"):
        target.pop("workspaces", None)
    return FactoryConfig.model_validate(data)
