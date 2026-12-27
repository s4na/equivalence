"""Align real publication markers with job identities before dropping local IDs."""

from sqlglot import exp

from . import batches
from .observation_json import observation_key
from .publication import verdict
from .sql import analyze, parse


def markers(reply):
    """A missing stream and an observed empty queue have different meanings."""
    if "enqueues" not in reply:
        return {}
    entries, children = reply["enqueues"], reply.get("jobs")
    if (
        not isinstance(entries, list)
        or not isinstance(children, list)
        or len(entries) != len(children)
    ):
        raise ValueError("incomplete publication markers")
    positions = []
    for marker, child in zip(entries, children, strict=True):
        if (
            not isinstance(marker, dict)
            or not isinstance(child, dict)
            or not isinstance(marker.get("id"), str)
            or not marker["id"]
            or marker["id"] != child.get("id")
            or type(marker.get("after")) is not int
            or not isinstance(reply.get("sql"), list)
            or not (positions[-1] if positions else 0)
            <= marker["after"]
            <= len(reply["sql"])
        ):
            raise ValueError("misaligned publication marker")
        positions.append(marker["after"])
    return {"enqueues": positions}


def complete_positions(parent, length, count):
    values = parent.get("enqueues")
    return (
        isinstance(values, list)
        and len(values) == count
        and all(type(n) is int and 0 <= n <= length for n in values)
        and values == sorted(values)
    )


def trace(mysql, positions):
    """Reconstruct checkpoints from the recorded SQL, never from text prefixes."""
    statements = [{"sql": sql, "args": []} for sql in mysql["statements"]]
    if observation_key(analyze(statements)) != observation_key(mysql):
        raise ValueError("inconsistent SQL effects")
    sequence = []
    cursor = 0
    for index in range(len(statements) + 1):
        while cursor < len(positions) and positions[cursor] == index:
            sequence.append("publish")
            cursor += 1
        if index == len(statements):
            break
        tree = parse(statements[index])
        if isinstance(tree, exp.Select):
            continue
        sequence.append(
            {
                exp.Transaction: "begin",
                exp.Commit: "commit",
                exp.Rollback: "rollback",
            }.get(type(tree), "write")
        )
    return sequence


def assess(record, target):
    """Check a request or one named job in a structurally validated capture."""
    unknown = {"result": "unknown"}
    jobs = record["jobs"]
    events = jobs["events"]
    if any(
        job["status"] != "completed" or job["attempts"] != 1 or job.get("issues")
        for job in events
    ):
        return unknown
    try:
        if observation_key(
            batches._net_state([{"state": jobs["foreground"]}, *events])
        ) != observation_key(record["state"]):
            return unknown
        if target == "@request":
            if record["profile"] != "mysql":
                return unknown
            index, parent = None, jobs
            mysql = {**record["mysql"], "effects": record["order"]["events"]}
            state = jobs["foreground"]
        else:
            selected = [
                (i, job) for i, job in enumerate(events) if job["kind"] == target
            ]
            if len(selected) != 1:
                return unknown
            ((index, parent),) = selected
            mysql, state = parent["mysql"], parent["state"]
        children = sum(event["parent"] == index for event in events)
        if not complete_positions(parent, len(mysql["statements"]), children):
            return unknown
        sequence = trace(mysql, parent["enqueues"])
        # Independent reads cannot attribute a change to a different table,
        # for example when an unobserved trigger updates a second table.
        tables = {
            table
            for effect in mysql["effects"]
            if effect["kind"] in ("insert", "update", "delete")
            for table in effect["tables"]
        }
        if not state.keys() <= tables:
            return unknown
    except (ValueError, KeyError, TypeError, RecursionError):
        return unknown
    return {
        "result": verdict(sequence, bool(state)),
        "events": sequence,
        "durable_change": bool(state),
    }
