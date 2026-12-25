"""Compare request-scoped observations using stable, application-defined names."""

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


def compare_case(left, right):
    for capture in (left, right):
        require(isinstance(capture, dict), "expected a request record")
        issues = capture.get("issues", {})
        require(
            isinstance(issues, dict) and issues.keys() <= set(LAYERS),
            "expected issues keyed by layer",
        )
    request = left.get("request")
    if (
        not isinstance(request, dict)
        or not request
        or observation_key(request) != observation_key(right.get("request"))
    ):
        return {
            "result": "unknown",
            "reason": "missing or different request",
            "layers": {},
        }

    layers = {}
    for layer in LAYERS:
        reasons = []
        for side, capture in (("left", left), ("right", right)):
            if layer in capture.get("issues", {}):
                reasons.append(f"{side}: {capture['issues'][layer]}")
            elif not isinstance(capture.get(layer), dict):
                reasons.append(f"{side}: missing observation")
            elif layer == "http" and not {"status", "body"} <= capture[layer].keys():
                reasons.append(f"{side}: incomplete HTTP response")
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
    counts = {name: Counter() for name in LAYERS}
    for case in sorted(left.keys() | right.keys()):
        row = compare_case(left.get(case, {}), right.get(case, {}))
        rows.append({"case": case, **row})
        for name in LAYERS:
            counts[name][
                row["layers"][name]["result"] if row["layers"] else "unknown"
            ] += 1
    return {
        "version": 1,
        "scope": "Observed request flows only. Paths are JSON pointers within each layer.",
        "observations": rows,
        "layer_counts": counts,
        "counts": Counter(row["result"] for row in rows),
    }
