"""Compare request-scoped observations using stable, application-defined names."""

import re
from collections import Counter

from .model import require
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


EVIDENCE = ("state", "order", "jobs", "sources")
ALL_LAYERS = LAYERS + EVIDENCE


def _layers(left, right):
    required = set()
    for record in (left, right):
        if "profile" in record:
            required.update(("http", "mysql", "order", "state"))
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


def _unknown(reason):
    return {"result": "unknown", "reason": reason, "layers": {}}


def _complete(layer, capture):
    data = capture.get(layer)
    if not isinstance(data, dict):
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
    if layer == "jobs":
        if not isinstance(data.get("foreground"), dict) or not isinstance(
            data.get("events"), list
        ):
            return False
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
                and _complete("mysql", {**job, "profile": "mysql"})
                and isinstance(job["mysql"].get("effects"), list)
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
        paths = list(changes(left[layer], right[layer]))
    elif layer == "http" and all(_complete(layer, row) for row in (left, right)):
        # Failed execution does not erase a concrete difference in status.
        a, b = left["http"]["status"], right["http"]["status"]
        if 100 <= a < 600 and 100 <= b < 600 and a != b:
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


def compare_case(left, right):
    for capture in (left, right):
        require(isinstance(capture, dict), "expected a request record")
        issues = capture.get("issues", {})
        require(
            isinstance(issues, dict) and issues.keys() <= set(ALL_LAYERS),
            "expected issues keyed by layer",
        )
    request = left.get("request")
    if (
        not isinstance(request, dict)
        or not request
        or observation_key(request) != observation_key(right.get("request"))
    ):
        return _unknown("missing or different request")
    if "profile" in left or "profile" in right:
        if any(
            r.get("profile") not in ("mysql", "mysql+sources") for r in (left, right)
        ):
            return _unknown("different or unsupported capture profiles")
        if left.get("projection", "sql") != right.get("projection", "sql"):
            return _unknown("different MySQL projections")
        if not _digest(left.get("initial")) or left["initial"] != right.get("initial"):
            return _unknown("missing or different initial database contents")
    elif any(key in record for record in (left, right) for key in EVIDENCE):
        return _unknown("missing capture profile")

    layers = {}
    for layer in _layers(left, right):
        if layer == "sources":
            layers[layer] = _compare_trials(left, right)
            continue
        paths, reasons = _compare_layer(layer, left, right)
        layers[layer] = _verdict(paths, reasons)

    results = {row["result"] for row in layers.values()}
    result = (
        "different"
        if "different" in results
        else "unknown"
        if "unknown" in results
        else "match"
    )
    return {"result": result, "layers": layers}


def _variation(base, current):
    """Describe within-app changes. This never contributes to the verdict."""
    if not current or not base.get("request") or not current.get("request"):
        return {"reason": "missing request"}
    if not _digest(base.get("initial")) or current.get("initial") != base["initial"]:
        return {"reason": "missing or different initial database contents"}
    if current.get("projection") != base.get("projection"):
        return {"reason": "incompatible projections"}
    paths = list(changes(base["request"], current["request"], "/request"))
    gaps = []
    for layer in _layers(base, current):
        if layer == "sources":
            continue
        diff, reasons = _compare_layer(layer, base, current)
        paths.extend(f"/{layer}{path}" for path in diff)
        if reasons:
            gaps.append(layer)
    return {"paths": paths, "unknown": gaps}


def flows(left, right, *, baseline=None):
    """Adapters supply normalized values, producer links and any coverage issues."""
    require(
        isinstance(left, dict) and isinstance(right, dict) and (left or right),
        "expected non-empty flow observations",
    )
    if baseline is not None:
        require(
            all(isinstance(side.get(baseline), dict) for side in (left, right)),
            "expected the named baseline on both sides",
        )
    rows = []
    counts = {}
    for case in sorted(left.keys() | right.keys()):
        row = compare_case(left.get(case, {}), right.get(case, {}))
        if baseline is not None and case != baseline:
            row["variation"] = {
                "baseline": baseline,
                "left": _variation(left[baseline], left.get(case)),
                "right": _variation(right[baseline], right.get(case)),
            }
        rows.append({"case": case, **row})
        for name in _layers(left.get(case, {}), right.get(case, {})):
            counts.setdefault(name, Counter())[
                row["layers"][name]["result"] if row["layers"] else "unknown"
            ] += 1
    return {
        "version": 1,
        "scope": "Observed request flows only. Paths are JSON pointers within each layer.",
        "observations": rows,
        "layer_counts": counts,
        "counts": Counter(row["result"] for row in rows),
    }
