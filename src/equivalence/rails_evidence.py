"""Keep Rails dispatch diagnostics separate from cross-language behavioral evidence."""

import json
from pathlib import Path

_TOPICS = json.loads(
    Path(__file__)
    .with_name("native")
    .joinpath("notification_topics.json")
    .read_text(encoding="utf-8")
)
_DIAGNOSTICS = {
    f"{action}.{family}": family
    for family, actions in _TOPICS.items()
    for action in actions
}


def complete(evidence, statements, jobs):
    if not isinstance(evidence, dict):
        return False
    if "dispatch" in evidence:
        from .dispatch import complete_dispatch

        if not complete_dispatch(evidence["dispatch"]):
            return False
    callbacks = evidence.get("callbacks")
    notifications = evidence.get("notifications")
    for capture in (callbacks, notifications):
        if (
            not isinstance(capture, dict)
            or capture.get("complete") is not True
            or not isinstance(capture.get("events"), list)
        ):
            return False
    if notifications.get("gaps") != [] or not notifications["events"]:
        return False
    for event in notifications["events"]:
        if (
            not isinstance(event, dict)
            or event.get("effect") is not False
            or event.get("failed") is not False
            or not isinstance(event.get("name"), str)
            or not isinstance(event.get("family"), str)
            or event["family"] != _DIAGNOSTICS.get(event["name"])
        ):
            return False
    before = [0, 0]
    for event in callbacks["events"]:
        if (
            not isinstance(event, dict)
            or event.get("kind") not in ("before", "after", "around", "halt")
            or not isinstance(event.get("chain"), str)
            or not event["chain"]
        ):
            return False
        for i, (key, count) in enumerate(
            (("after_sql", statements), ("after_jobs", jobs))
        ):
            if key == "after_jobs" and key not in event and not jobs:
                continue
            pos = event.get(key)
            if type(pos) is not int or not before[i] <= pos <= count:
                return False
            before[i] = pos
    return True


def gaps(record):
    """A driver can attach optional evidence for individual operations, never infer unreported effects."""
    if "rails" not in record:
        return []
    traces = record["rails"]
    if not isinstance(traces, dict) or not traces:
        return ["invalid Rails observations"]
    jobs = record.get("jobs", {})
    events = jobs.get("events", []) if isinstance(jobs, dict) else []
    if not isinstance(events, list):
        return ["invalid Rails job observations"]
    targets = {str(i): event for i, event in enumerate(events)}
    if "request" in record:
        targets["request"] = record
    issues = []
    for name, evidence in traces.items():
        event = targets.get(name)
        mysql = event.get("mysql") if isinstance(event, dict) else None
        statements = mysql.get("statements") if isinstance(mysql, dict) else None
        parent = None if name == "request" else name
        children = sum(
            isinstance(job, dict)
            and (None if job.get("parent") is None else str(job["parent"])) == parent
            for job in events
        )
        if not isinstance(statements, list) or not complete(
            evidence, len(statements), children
        ):
            issues.append(f"unverified Rails dispatch or effects at {name}")
    return issues
