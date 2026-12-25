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


EVIDENCE = ("state", "order", "sources")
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
        return type(data.get("status")) is int and "body" in data
    if (
        layer == "mysql"
        and "profile" in capture
        and capture.get("projection") != "adapter"
    ):
        return isinstance(data.get("statements"), list) and all(
            isinstance(sql, str) and sql for sql in data["statements"]
        )
    if layer == "order":
        return isinstance(data.get("events"), list)
    if layer == "sources":
        if sorted(data) != capture.get("fixtures"):
            return False
        return all(
            isinstance(item, dict)
            and isinstance(item.get("mysql"), dict)
            and isinstance(item.get("order"), dict)
            and isinstance(item["order"].get("events"), list)
            and isinstance(item.get("http"), dict)
            and {"status", "body"} <= item["http"].keys()
            and item.get("source")
            and isinstance(item.get("paths"), list)
            for item in data.values()
        )
    return True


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
        profile = left.get("profile")
        if profile not in ("mysql", "mysql+sources") or profile != right.get("profile"):
            return _unknown("different or unsupported capture profiles")
        if left.get("projection", "sql") != right.get("projection", "sql"):
            return _unknown("different MySQL projections")
        if not _digest(left.get("initial")) or left["initial"] != right.get("initial"):
            return _unknown("missing or different initial database contents")
        if profile == "mysql+sources":
            trials = left.get("fixtures")
            if (
                not isinstance(trials, list)
                or not trials
                or not all(_digest(label) for label in trials)
                or sorted(set(trials)) != trials
                or trials != right.get("fixtures")
            ):
                return _unknown("missing or different source fixtures")
    elif any(key in record for record in (left, right) for key in EVIDENCE):
        return _unknown("missing capture profile")

    layers = {}
    for layer in _layers(left, right):
        reasons = []
        for side, capture in (("left", left), ("right", right)):
            if layer in capture.get("issues", {}):
                reasons.append(f"{side}: {capture['issues'][layer]}")
            elif not _complete(layer, capture):
                reasons.append(f"{side}: missing or incomplete observation")
        if reasons:
            layers[layer] = {"result": "unknown", "reasons": reasons}
        else:
            paths = list(changes(left[layer], right[layer]))
            layers[layer] = {
                "result": "different" if paths else "match",
                "paths": paths,
            }

    results = {row["result"] for row in layers.values()}
    result = (
        "different"
        if "different" in results
        else "unknown"
        if "unknown" in results
        else "match"
    )
    return {"result": result, "layers": layers}


def flows(left, right):
    """Adapters supply normalized values, producer links and any coverage issues."""
    require(
        isinstance(left, dict) and isinstance(right, dict) and (left or right),
        "expected non-empty flow observations",
    )
    rows = []
    counts = {}
    for case in sorted(left.keys() | right.keys()):
        row = compare_case(left.get(case, {}), right.get(case, {}))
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
