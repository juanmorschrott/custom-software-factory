from factory.config import TrackerConfig
from factory.trackers.base import TrackerAdapter
from factory.trackers.jira import JiraTracker
from factory.trackers.linear import LinearTracker


def build_tracker(config: TrackerConfig) -> TrackerAdapter:
    if config.kind == "linear":
        return LinearTracker(config)
    if config.kind == "jira":
        return JiraTracker(config)
    raise NotImplementedError(f"tracker '{config.kind}' is not supported")


__all__ = ["TrackerAdapter", "build_tracker"]
