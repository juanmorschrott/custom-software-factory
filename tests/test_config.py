import pytest
from pydantic import ValidationError

from factory.config import load_config

STATES = (
    "{needs_info: 'label:i', needs_approval: 'label:n', approved: 'label:a', "
    "in_progress: Doing, in_review: 'label:r', done: Done, rejected: Canceled}"
)


def write(tmp_path, kind="linear", states=STATES, extra=""):
    path = tmp_path / "config.yaml"
    path.write_text(f"""
tracker:
  kind: {kind}
  states: {states}
  linear: {{api_key: "${{LINEAR_API_KEY}}", team: ENG}}
  jira: {{url: "${{JIRA_URL}}", email: "${{JIRA_EMAIL}}", api_token: "t", project: ENG}}
target: {{repo: acme/app, workspaces: "${{FACTORY_WORKSPACES}}"}}
{extra}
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


def test_every_factory_state_must_be_mapped(tmp_path, monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "lin_api_abc")
    path = write(tmp_path, states=STATES.replace("in_review: 'label:r', ", ""))
    with pytest.raises(ValidationError, match=r"tracker\.states is missing: in_review") as error:
        load_config(path)
    assert "lin_api_abc" not in str(error.value)  # the message ends up in the logs


@pytest.mark.parametrize(
    ("extra", "key"),
    [
        ("sandbx: {enabled: false}", "sandbx"),
        ("ci: {max_fix_attempt: 5}", "ci.max_fix_attempt"),
        ("agents: {implementor: {max_turns: 80}}", "agents.implementor"),
        ("agents: {triage: {max_turn: 80}}", "agents.triage.max_turn"),
    ],
)
def test_misspelled_keys_are_errors(tmp_path, extra, key):
    with pytest.raises(ValidationError) as error:
        load_config(write(tmp_path, extra=extra))
    assert key in str(error.value)


def test_repo_config_yaml_loads(monkeypatch):
    monkeypatch.setenv("LINEAR_API_KEY", "lin_api_abc")
    config = load_config("config.yaml")
    assert config.tracker.linear is not None
    assert config.tracker.kind == "linear" and config.tracker.linear.team == "JUA"
    assert config.target.repo == "juanmorschrott/api-rest"
