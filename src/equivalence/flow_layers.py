"""Decide which layers were observed and compare evidence within one layer."""

import re
from collections import Counter

from . import batches, checkpoints, contracts, races, snapshots
from .delivery import compare_receipts
from .flow_fields import ALL_LAYERS, LAYERS, changes, timeline_calls
from .rails_evidence import gaps as rails_gaps


def layer_names(left, right, required=()):
    required = set(required)
    for record in (left, right):
        if record.get("profile") in (races.PROFILE, races.SERVICE_PROFILE):
            required.add("races")
            continue
        if record.get("profile") == snapshots.PROFILE:
            required.update(("http", "state"))
        elif "profile" in record:
            required.update(("mysql", "order", "state"))
            required.add("jobs" if record["profile"] == batches.PROFILE else "http")
            if record.get("projection") == "adapter":
                required.update(LAYERS)
            if record["profile"] == "mysql+sources":
                required.add("sources")
        elif record:
            required.update(LAYERS)
        required.update(record.keys())
        required.update(record.get("issues", {}))
    return [name for name in ALL_LAYERS if name in required]


def _timeline_complete(capture):
    # The nth occurrence of a service refers to its nth recorded call.
    timeline = capture.get("timeline")
    labels = timeline_calls(capture)
    if not isinstance(timeline, dict) or not isinstance(labels, dict):
        return False
    events = timeline.get("events")
    return (
        {"mysql"} < labels.keys() <= {"mysql", "redis", "search"}
        and isinstance(events, list)
        and all(isinstance(name, str) and name in labels for name in events)
        and all(
            isinstance(calls, list) and all(isinstance(s, str) and s for s in calls)
            for calls in labels.values()
        )
        and Counter(events)
        == {name: len(calls) for name, calls in labels.items() if calls}
    )


def complete(layer, capture):
    data = capture.get(layer)
    if not isinstance(data, dict):
        return False
    if capture.get("profile") == snapshots.PROFILE:
        if layer == "state":
            return contracts.valid_state(data) and snapshots.covers(
                snapshots.scope(capture), data
            )
        if layer != "http" or not data.keys() <= {"status", "body", "headers"}:
            return False
    if layer == "http":
        return (
            type(data.get("status")) is int
            and 100 <= data["status"] < 600
            and "body" in data
        )
    if (
        layer == "mysql"
        and "profile" in capture
        and capture.get("projection") != "adapter"
    ):
        return isinstance(data.get("statements"), list) and all(
            isinstance(sql, str) and sql for sql in data["statements"]
        )
    if layer == "timeline":
        return not (
            capture.get("issues", {}).keys()
            & {"mysql", "redis", "search", "order", "jobs"}
        ) and _timeline_complete(capture)
    if layer == "jobs":
        if not isinstance(data.get("foreground"), dict) or not isinstance(
            data.get("events"), list
        ):
            return False
        parents = Counter()
        for index, job in enumerate(data["events"]):
            if not isinstance(job, dict) or "parent" not in job:
                return False
            parent = job["parent"]
            if not (
                (parent is None or type(parent) is int and 0 <= parent < index)
                and isinstance(job.get("kind"), str)
                and job["kind"]
                and isinstance(job.get("args"), (list, dict))
                and job.get("status") in ("completed", "failed")
                and type(job.get("attempts")) is int
                and job["attempts"] > 0
                and isinstance(job.get("state"), dict)
                and "projection" not in job
                and complete("mysql", {**job, "profile": "mysql"})
                and isinstance(job["mysql"].get("effects"), list)
                and (
                    ("timeline" not in capture and "timeline" not in job)
                    or _timeline_complete(job)
                )
            ):
                return False
            parents[parent] += 1
        for index, job in enumerate(data["events"]):
            if "enqueues" in job and not checkpoints.complete_positions(
                job, len(job["mysql"]["statements"]), parents[index]
            ):
                return False
        if "enqueues" in data:
            mysql = capture.get("mysql")
            if (
                capture.get("profile") == batches.PROFILE
                or not isinstance(mysql, dict)
                or not isinstance(mysql.get("statements"), list)
                or not checkpoints.complete_positions(
                    data, len(mysql["statements"]), parents[None]
                )
            ):
                return False
    if layer == "order":
        return isinstance(data.get("events"), list)
    return True


def verdict(paths, reasons):
    if paths:
        return {
            "result": "different",
            "paths": paths,
            **({"reasons": reasons} if reasons else {}),
        }
    if reasons:
        return {"result": "unknown", "reasons": reasons}
    return {"result": "match", "paths": []}


def compare_layer(layer, left, right):
    reasons = []
    for side, capture in (("left", left), ("right", right)):
        if layer in capture.get("issues", {}):
            reasons.append(f"{side}: {capture['issues'][layer]}")
        elif not complete(layer, capture):
            reasons.append(f"{side}: missing or incomplete observation")
    paths = []
    if not reasons:
        if layer == "http" and left.get("profile") == snapshots.PROFILE:
            return snapshots.http_changes(left[layer], right[layer], changes)
        paths = list(changes(left[layer], right[layer]))
        if layer == "jobs":
            # Legacy recordings have no publication timing. Do not turn a
            # difference in probe support into an application difference.
            missing = [
                p for p in paths if re.fullmatch(r"(?:/events/\d+)?/enqueues", p)
            ]
            if missing:
                reasons.append("publication timing unavailable on one side")
                paths = [p for p in paths if p not in missing]
    elif layer == "http" and all(
        isinstance(row.get("http"), dict) for row in (left, right)
    ):
        # Failed execution does not erase a concrete difference in status.
        a, b = (row["http"].get("status") for row in (left, right))
        if (
            all(type(value) is int and 100 <= value < 600 for value in (a, b))
            and a != b
        ):
            paths = ["/status"]
    return paths, reasons


def _worker_calls(capture, layer):
    return complete("jobs", capture) and any(
        isinstance(event.get(layer), dict) and event[layer].get("calls")
        for event in capture["jobs"]["events"]
    )


def snapshot_gap(left, right):
    if not any(row.get("profile") == snapshots.PROFILE for row in (left, right)):
        return None
    columns = snapshots.scope(left)
    if (
        not columns
        or columns != snapshots.scope(right)
        or left.get("selection") != right.get("selection")
        or not all(contracts.valid_request(row.get("request")) for row in (left, right))
    ):
        return "missing or incompatible snapshot scope, selection or request"
    if all(
        "state" not in row.get("issues", {}) and complete("state", row)
        for row in (left, right)
    ) and not snapshots.same_start(left["state"], right["state"]):
        return "conflicting initial rows"
    return None


def assess_layer(layer, left, right, *, required, is_batch):
    """Apply case requirements after comparing the recorded evidence."""
    if layer == "delivery":
        result = compare_receipts(left.get(layer), right.get(layer))
        for side, capture in (("left", left), ("right", right)):
            if layer in capture.get("issues", {}):
                result.setdefault("reasons", []).append(f"{side}: incomplete delivery")
                if result["result"] == "match":
                    result["result"] = "unknown"
        return result
    paths, reasons = compare_layer(layer, left, right)
    if (
        is_batch
        and layer == "jobs"
        and not paths
        and any(job["status"] == "failed" for job in left["jobs"]["events"])
    ):
        reasons.append("batch contains a failed job")
    if (
        not reasons
        and layer in required
        and layer in ("redis", "search", "params", "assembly", "links")
    ):
        for side, cap in (("left", left), ("right", right)):
            data = cap[layer]
            if not data or (
                layer in ("redis", "search")
                and "calls" in data
                and not data["calls"]
                and not _worker_calls(cap, layer)
            ):
                reasons.append(f"{side}: empty required observation")
        if reasons:
            paths = []
    return verdict(paths, reasons)


def rails_diagnostics(left, right):
    diagnostics = {}
    gaps = []
    for side, capture in (("left", left), ("right", right)):
        if "rails" in capture:
            diagnostics[side] = capture["rails"]
            gaps.extend(f"{side}: {gap}" for gap in rails_gaps(capture))
    return diagnostics, gaps
