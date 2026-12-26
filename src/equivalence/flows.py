"""Compare request-scoped observations using stable, application-defined names."""

import re
from collections import Counter

from . import batches, checkpoints, races, snapshots
from . import contracts as acceptance
from .contract_result import aggregate
from .model import require
from .rails_evidence import gaps as rails_gaps
from .runtime import observation_key

LAYERS = ("params", "redis", "search", "mysql", "assembly", "links", "http")


def changes(a, b, path=""):
    """Return JSON pointers. Preserve order, absence, nulls and JSON scalar types."""
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(a.keys() | b.keys()):
            token = key.replace("~", "~0").replace("/", "~1")
            child = f"{path}/{token}"
            if key not in a or key not in b:
                yield child
            else:
                yield from changes(a[key], b[key], child)
    elif isinstance(a, list) and isinstance(b, list):
        for index in range(max(len(a), len(b))):
            child = f"{path}/{index}"
            if index >= min(len(a), len(b)):
                yield child
            else:
                yield from changes(a[index], b[index], child)
    elif observation_key(a) != observation_key(b):
        yield path


EVIDENCE = ("state", "order", "timeline", "jobs", "sources", "delivery")
ALL_LAYERS = LAYERS + EVIDENCE + ("races",)


def _layers(left, right, required=()):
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


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def call_labels(mysql, services):
    """Keep the names needed for ordinal lookup, without copying service results."""
    if not isinstance(mysql, dict):
        return None
    labels = {"mysql": mysql.get("statements")}
    for service, key in (("redis", "command"), ("search", "path")):
        if service not in services:
            continue
        data = services[service]
        if not isinstance(data, dict) or not isinstance(data.get("calls"), list):
            return None
        labels[service] = [
            c.get(key) if isinstance(c, dict) else None for c in data["calls"]
        ]
    return labels


def timeline_calls(capture):
    if capture.get("projection") == "adapter":
        return capture.get("timeline_calls")
    return call_labels(capture.get("mysql"), capture)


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


def _complete(layer, capture):
    data = capture.get(layer)
    if not isinstance(data, dict):
        return False
    if capture.get("profile") == snapshots.PROFILE:
        if layer == "state":
            return acceptance.valid_state(data) and snapshots.covers(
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
                and _complete("mysql", {**job, "profile": "mysql"})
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


def _verdict(paths, reasons):
    if paths:
        return {
            "result": "different",
            "paths": paths,
            **({"reasons": reasons} if reasons else {}),
        }
    if reasons:
        return {"result": "unknown", "reasons": reasons}
    return {"result": "match", "paths": []}


def _compare_layer(layer, left, right):
    reasons = []
    for side, capture in (("left", left), ("right", right)):
        if layer in capture.get("issues", {}):
            reasons.append(f"{side}: {capture['issues'][layer]}")
        elif not _complete(layer, capture):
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


def _trial_index(record, side, reasons):
    data = record.get("sources")
    trials = record.get("fixtures")
    if (
        record.get("profile") != "mysql+sources"
        or not isinstance(data, dict)
        or not data
        or not all(_digest(label) for label in data)
        or sorted(data) != trials
        or record.get("initial") in data
    ):
        reasons.append(f"{side}: missing or invalid trials")
        return {}
    return data


def _compare_trials(left, right):
    # Compare every common fixture independently. A rejected fixture cannot
    # invalidate evidence already obtained from the baseline or another pair.
    reasons = []
    for side, row in (("left", left), ("right", right)):
        if "sources" in row.get("issues", {}):
            reasons.append(f"{side}: {row['issues']['sources']}")
    a = _trial_index(left, "left", reasons)
    b = _trial_index(right, "right", reasons)
    if a.keys() != b.keys():
        reasons.append("different source fixtures")
    paths = []
    for label in sorted(a.keys() & b.keys()):
        x, y = a[label], b[label]
        if not all(
            isinstance(t, dict)
            and isinstance(t.get("source"), str)
            and t["source"]
            and isinstance(t.get("issues", {}), dict)
            and t.get("issues", {}).keys() <= set(ALL_LAYERS)
            and isinstance(t.get("paths"), list)
            and all(isinstance(p, str) for p in t["paths"])
            for t in (x, y)
        ):
            reasons.append("incomplete trial")
            continue
        pair = [
            {**item, "profile": "mysql", "projection": left.get("projection")}
            for item in (x, y)
        ]
        required = set(_layers(*pair)) | set(_layers(left, right))
        for layer in ALL_LAYERS:
            if layer == "sources" or layer not in required:
                continue
            if layer == "state" and layer not in x and layer not in y:
                continue  # Earlier captures omitted empty deltas.
            diff, gaps = _compare_layer(layer, *pair)
            paths.extend(f"/{label}/{layer}{p}" for p in diff)
            reasons.extend(f"{label}/{layer}: {msg}" for msg in gaps)
        paths.extend(changes(x["source"], y["source"], f"/{label}/source"))
        if not any("http" in item.get("issues", {}) for item in pair):
            paths.extend(changes(x["paths"], y["paths"], f"/{label}/paths"))
    return _verdict(paths, reasons)


def _worker_calls(capture, layer):
    return _complete("jobs", capture) and any(
        isinstance(event.get(layer), dict) and event[layer].get("calls")
        for event in capture["jobs"]["events"]
    )


def _reads_only(capture):
    sql = capture.get("mysql", {}).get("statements")
    return isinstance(sql, list) and all(
        isinstance(statement, str) and statement.startswith("SELECT ")
        for statement in sql
    )


def _impact(layers, left, right):
    """Classify observed differences without weakening the comparison verdict."""
    changed = {name for name, layer in layers.items() if layer["result"] == "different"}
    if not changed:
        return (
            "unknown"
            if any(x["result"] == "unknown" for x in layers.values())
            else "match"
        )
    # An external operation, saved row, lock or response change merits the
    # same priority even if other layers are missing. SQL with equal effects
    # is a candidate implementation change only for two read-only traces.
    if changed - {"params", "links", "assembly", "mysql"}:
        return "behavior"
    if "mysql" in changed and not all(_reads_only(c) for c in (left, right)):
        return "behavior"
    if any(x["result"] == "unknown" for x in layers.values()):
        return "unknown"
    return "implementation"


def _snapshot_gap(left, right):
    if not any(row.get("profile") == snapshots.PROFILE for row in (left, right)):
        return None
    columns = snapshots.scope(left)
    if (
        not columns
        or columns != snapshots.scope(right)
        or left.get("selection") != right.get("selection")
        or not all(
            acceptance.valid_request(row.get("request")) for row in (left, right)
        )
    ):
        return "missing or incompatible snapshot scope, selection or request"
    if all(
        "state" not in row.get("issues", {}) and _complete("state", row)
        for row in (left, right)
    ) and not snapshots.same_start(left["state"], right["state"]):
        return "conflicting initial rows"
    return None


def compare_case(left, right, *, required=()):
    require(
        isinstance(required, (list, tuple, set))
        and all(k in ALL_LAYERS for k in required),
        "unknown required layer",
    )
    for capture in (left, right):
        require(isinstance(capture, dict), "expected a request record")
        issues = capture.get("issues", {})
        require(
            isinstance(issues, dict) and issues.keys() <= set(ALL_LAYERS),
            "expected issues keyed by layer",
        )
    names = _layers(left, right, required)
    racing = any(
        "scenario" in row
        or "races" in row
        or row.get("profile") in (races.PROFILE, races.SERVICE_PROFILE)
        for row in (left, right)
    )
    absent = (
        [k for k in required if k != "races"]
        if racing
        else [k for k in LAYERS + EVIDENCE if k not in left and k not in right]
    )

    def unknown(reason):
        return {
            "result": "unknown",
            "reason": reason,
            "layers": {},
            "impact": "unknown",
            "gaps": names,
            "not_recorded": absent,
        }

    if racing:
        if not all(races.verified(row) for row in (left, right)):
            return unknown("missing or inconsistent concurrency evidence")
        if left["initial"] != right["initial"] or observation_key(
            left["scenario"]
        ) != observation_key(right["scenario"]):
            return unknown("different concurrency inputs or starting data")
        # Compare the controls and verdict. Different legal interleavings
        # need not produce the same winner on the two applications.
        paths = list(changes(left["serial"], right["serial"], "/serial"))
        if left["result"] != right["result"]:
            paths.append("/result")
        layers = {"races": _verdict(paths, [])}
        for name in left["scenario"].get("targets", {}):
            a, b = (races.service_view(row, name) for row in (left, right))
            if observation_key(a["serial"][0]["state"]["before"]) != observation_key(
                b["serial"][0]["state"]["before"]
            ):
                return unknown("different starting service data")
            layers[name] = _verdict(list(changes(a, b)), [])
        if not paths and left["result"] == "conflict":
            layers["races"] = _verdict([], ["a conflict was observed on both sides"])
        missing = [layer for layer in required if layer not in layers]
        for name in missing:
            layers[name] = _verdict([], ["unavailable for concurrency trials"])
        impact = _impact(layers, left, right)
        return {
            "result": "different" if impact == "behavior" else impact,
            "impact": impact,
            "layers": layers,
            "gaps": missing,
            "not_recorded": missing,
        }

    is_batch = any(
        "batch" in row or row.get("profile") == batches.PROFILE for row in (left, right)
    )
    if is_batch:
        if not all(
            row.get("profile") == batches.PROFILE
            and not row.keys()
            & {"request", "http", "projection", "sources", "fixtures"}
            and _complete("jobs", row)
            and batches.consistent(row)
            for row in (left, right)
        ):
            return unknown("missing or inconsistent batch evidence")
        if observation_key(left["batch"]) != observation_key(right["batch"]):
            return unknown("different batch inputs")
    request = left.get("request")
    if not is_batch and (
        not isinstance(request, dict)
        or not request
        or observation_key(request) != observation_key(right.get("request"))
    ):
        return unknown("missing or different request")
    if "profile" in left or "profile" in right:
        if reason := _snapshot_gap(left, right):
            return unknown(reason)
        if (
            not is_batch
            and left.get("profile") != snapshots.PROFILE
            and any(
                r.get("profile") not in ("mysql", "mysql+sources")
                for r in (left, right)
            )
        ):
            return unknown("different or unsupported capture profiles")
        if left.get("projection", "sql") != right.get("projection", "sql"):
            return unknown("different MySQL projections")
        if not _digest(left.get("initial")) or left["initial"] != right.get("initial"):
            return unknown("missing or different initial database contents")
    elif any(key in record for record in (left, right) for key in EVIDENCE):
        return unknown("missing capture profile")

    layers = {}
    for layer in names:
        if layer == "delivery":
            from .delivery import compare_receipts

            verdict = compare_receipts(left.get(layer), right.get(layer))
            for side, capture in (("left", left), ("right", right)):
                if layer in capture.get("issues", {}):
                    verdict.setdefault("reasons", []).append(
                        f"{side}: incomplete delivery"
                    )
                    if verdict["result"] == "match":
                        verdict["result"] = "unknown"
            layers[layer] = verdict
            continue
        if layer == "sources":
            layers[layer] = _compare_trials(left, right)
            continue
        paths, reasons = _compare_layer(layer, left, right)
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
        layers[layer] = _verdict(paths, reasons)

    diagnostics = {}
    gaps = []
    for side, capture in (("left", left), ("right", right)):
        if "rails" in capture:
            diagnostics[side] = capture["rails"]
            gaps.extend(f"{side}: {gap}" for gap in rails_gaps(capture))
    if gaps:
        layers["rails"] = _verdict([], gaps)
    results = {row["result"] for row in layers.values()}
    result = (
        "different"
        if "different" in results
        else "unknown"
        if "unknown" in results
        else "match"
    )
    return {
        "result": result,
        "layers": layers,
        **({"rails": diagnostics} if diagnostics else {}),
        "impact": _impact(layers, left, right),
        "gaps": [name for name, layer in layers.items() if layer.get("reasons")],
        "not_recorded": absent,
    }


def _variation(base, current):
    """Describe within-app changes. This never contributes to the verdict."""
    if "scenario" in base or (current and "scenario" in current):
        return {"reason": "concurrency trials use their own serial controls"}
    field = "batch" if "batch" in base else "request"
    if not current or not base.get(field) or not current.get(field):
        if field == "batch":
            return {"reason": "missing batch"}
        return {"reason": "missing request"}
    if not _digest(base.get("initial")) or current.get("initial") != base["initial"]:
        return {"reason": "missing or different initial database contents"}
    if current.get("projection") != base.get("projection"):
        return {"reason": "incompatible projections"}
    if reason := _snapshot_gap(base, current):
        return {"reason": reason}
    if field == "batch" and any(
        not _complete("jobs", record) or not batches.consistent(record)
        for record in (base, current)
    ):
        return {"reason": "incomplete batch evidence"}
    paths = list(changes(base[field], current[field], "/" + field))
    gaps = []
    for layer in _layers(base, current):
        if layer == "sources":
            continue
        diff, reasons = _compare_layer(layer, base, current)
        paths.extend(f"/{layer}{path}" for path in diff)
        if reasons:
            gaps.append(layer)
    return {"paths": paths, "unknown": gaps}


def _publication(capture, target):
    # A missing peer or a different initial state prevents comparison,
    # but cannot erase a verified violation in this execution.
    unknown = {"result": "unknown"}
    if (
        not _digest(capture.get("initial"))
        or capture.get("profile") not in ("mysql", batches.PROFILE)
        or capture.get("projection", "sql") != "sql"
        or capture.get("issues")
        or capture.keys() & {"scenario", "races"}
        or not all(
            _complete(name, capture) for name in ("jobs", "mysql", "order", "state")
        )
    ):
        return unknown
    if capture["profile"] == batches.PROFILE:
        if capture.keys() & {
            "request",
            "http",
            "projection",
            "sources",
            "fixtures",
        } or not batches.consistent(capture):
            return unknown
    elif (
        "batch" in capture
        or not acceptance.valid_request(capture.get("request"))
        or not _complete("http", capture)
    ):
        return unknown
    return checkpoints.assess(capture, target)


def _contract_layers(record):
    profile = record.get("profile")
    if profile == snapshots.PROFILE and not snapshots.scope(record):
        return set()
    if (
        not _digest(record.get("initial"))
        or profile not in ("mysql", batches.PROFILE, snapshots.PROFILE)
        or record.get("projection", "sql") != "sql"
        or record.keys() & {"races", "scenario"}
    ):
        return set()
    valid = {
        name
        for name in ("http", "mysql", "order", "jobs", "state")
        if _complete(name, record) and name not in record.get("issues", {})
    }
    if profile == batches.PROFILE:
        if (
            "jobs" not in valid
            or record.keys() & {"request", "http", "projection", "sources", "fixtures"}
            or not batches.consistent(record)
        ):
            return set()
        valid.add("batch")
    elif "batch" in record or not acceptance.valid_request(record.get("request")):
        return set()
    else:
        valid.add("request")
    if "jobs" in valid:
        jobs = record["jobs"]
        if any(job.get("issues") for job in jobs["events"]):
            valid.difference_update({"jobs", "state"})
        try:
            net = batches._net_state([{"state": jobs["foreground"]}, *jobs["events"]])
            if "state" in valid and observation_key(net) != observation_key(
                record["state"]
            ):
                valid.difference_update({"state", "jobs"})
        except (ValueError, TypeError):
            valid.difference_update({"state", "jobs"})
    return valid


def flows(
    left,
    right,
    *,
    baseline=None,
    required=(),
    requirements=None,
    publish_after_commit=None,
    contracts=None,
):
    if contracts is not None:
        acceptance.validate(contracts)
        require(publish_after_commit is None, "select one source of publication checks")
    """Adapters supply normalized values, producer links and any coverage issues."""
    require(
        isinstance(left, dict)
        and isinstance(right, dict)
        and (left or right or requirements or contracts),
        "expected non-empty flow observations",
    )
    if baseline is not None:
        require(
            all(isinstance(side.get(baseline), dict) for side in (left, right)),
            "expected the named baseline on both sides",
        )
    if requirements is None:
        requirements = {}
    require(
        isinstance(requirements, dict)
        and all(
            isinstance(case, str)
            and case
            and isinstance(names, list)
            and names
            and all(name in ALL_LAYERS for name in names)
            for case, names in requirements.items()
        ),
        "expected nonempty per-case layer lists",
    )
    rows = []
    counts = {}
    for case in sorted(
        left.keys() | right.keys() | requirements.keys() | (contracts or {}).keys()
    ):
        needed = [*required, *requirements.get(case, ())]
        a, b = left.get(case, {}), right.get(case, {})
        row = compare_case(a, b, required=needed)
        if contracts is not None:
            readings = {
                side: acceptance.inspect(
                    capture,
                    contracts.get(case),
                    _contract_layers(capture),
                    changes,
                    _publication,
                )
                for side, capture in (("left", a), ("right", b))
            }
            outcome = aggregate([item["result"] for item in readings.values()])
            row["contract"] = {"result": outcome, **readings}
        if publish_after_commit is not None:
            require(
                isinstance(publish_after_commit, str) and publish_after_commit.strip(),
                "expected a job kind or @request",
            )
            row["publication"] = {"target": publish_after_commit}
            for side, capture in (("left", a), ("right", b)):
                row["publication"][side] = _publication(capture, publish_after_commit)
        if baseline is not None and case != baseline:
            row["variation"] = {
                "baseline": baseline,
                "left": _variation(left[baseline], left.get(case)),
                "right": _variation(right[baseline], right.get(case)),
            }
        rows.append({"case": case, **row})
        for name in row["layers"] or row["gaps"]:
            counts.setdefault(name, Counter())[
                row["layers"][name]["result"] if row["layers"] else "unknown"
            ] += 1
    return {
        "version": 1,
        "scope": "Observed requests and batches only. Paths are JSON pointers within each layer.",
        "observations": rows,
        **(
            {"contract_counts": Counter(row["contract"]["result"] for row in rows)}
            if contracts is not None
            else {}
        ),
        "impact_counts": Counter(row["impact"] for row in rows),
        "unrecorded_counts": Counter(
            name for row in rows for name in row["not_recorded"]
        ),
        "layer_counts": counts,
        "counts": Counter(row["result"] for row in rows),
    }
