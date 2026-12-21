import pytest
from pydantic import ValidationError

from factory.config import load_config


def write(tmp_path, kind):
    path = tmp_path / "config.yaml"
    path.write_text(f"""
tracker:
  kind: {kind}
  states: {{needs_approval: "label:x"}}
  linear: {{api_key: "${{LINEAR_API_KEY}}", team: ENG}}
  jira: {{url: "${{JIRA_URL}}", email: "${{JIRA_EMAIL}}", api_token: "t", project: ENG}}
target: {{repo: acme/app, workspaces: "${{FACTORY_WORKSPACES}}"}}
""")
    return path


def test_env_vars_are_expanded_and_unused_tracker_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "lin_api_abc")
    config = load_config(write(tmp_path, "linear"))
    assert config.tracker.linear is not None
    assert config.tracker.linear.api_key == "lin_api_abc"
    assert config.tracker.jira is None
    assert config.target.base_branch == "main" and config.target.workspaces == ".workspaces"


def test_section_for_kind_is_required(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("tracker: {kind: jira, states: {}}")
    with pytest.raises(ValidationError, match=r"tracker\.jira is missing"):
        load_config(path)


def test_repo_config_yaml_loads(monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "lin_api_abc")
    config = load_config("config.yaml")
    assert config.tracker.linear is not None
    assert config.tracker.kind == "linear" and config.tracker.linear.team == "JUA"
    assert config.target.repo == "juanmorschrott/api-rest"
