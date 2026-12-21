from factory.config import TrackerConfig
from factory.trackers.base import TrackerAdapter


def build_tracker(config: TrackerConfig) -> TrackerAdapter:
    if config.kind == "linear":
        from factory.trackers.linear import LinearTracker

        return LinearTracker(config)
    if config.kind == "jira":
        from factory.trackers.jira import JiraTracker

        return JiraTracker(config)
    raise NotImplementedError(f"tracker '{config.kind}' is not supported")


__all__ = ["TrackerAdapter", "build_tracker"]
