"""Compare two captures or describe variation from one application's baseline."""

from . import batches, races, snapshots
from .flow_fields import ALL_LAYERS, EVIDENCE, LAYERS, changes, valid_digest
from .flow_layers import (
    assess_layer,
    compare_layer,
    complete,
    layer_names,
    rails_diagnostics,
    snapshot_gap,
    verdict,
)
from .model import require
from .observation_json import observation_key


def _trial_index(record, side, reasons):
    data = record.get("sources")
    trials = record.get("fixtures")
    if (
        record.get("profile") != "mysql+sources"
        or not isinstance(data, dict)
        or not data
        or not all(valid_digest(label) for label in data)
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
        required = set(layer_names(*pair)) | set(layer_names(left, right))
        for layer in ALL_LAYERS:
            if layer == "sources" or layer not in required:
                continue
            if layer == "state" and layer not in x and layer not in y:
                continue  # Earlier captures omitted empty deltas.
            diff, gaps = compare_layer(layer, *pair)
            paths.extend(f"/{label}/{layer}{p}" for p in diff)
            reasons.extend(f"{label}/{layer}: {msg}" for msg in gaps)
        paths.extend(changes(x["source"], y["source"], f"/{label}/source"))
        if not any("http" in item.get("issues", {}) for item in pair):
            paths.extend(changes(x["paths"], y["paths"], f"/{label}/paths"))
    return verdict(paths, reasons)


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


def _compare_races(left, right, required, unknown):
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
    layers = {"races": verdict(paths, [])}
    for name in left["scenario"].get("targets", {}):
        a, b = (races.service_view(row, name) for row in (left, right))
        if observation_key(a["serial"][0]["state"]["before"]) != observation_key(
            b["serial"][0]["state"]["before"]
        ):
            return unknown("different starting service data")
        layers[name] = verdict(list(changes(a, b)), [])
    if not paths and left["result"] == "conflict":
        layers["races"] = verdict([], ["a conflict was observed on both sides"])
    missing = [layer for layer in required if layer not in layers]
    for name in missing:
        layers[name] = verdict([], ["unavailable for concurrency trials"])
    impact = _impact(layers, left, right)
    return {
        "result": "different" if impact == "behavior" else impact,
        "impact": impact,
        "layers": layers,
        "gaps": missing,
        "not_recorded": missing,
    }


def _input_gap(left, right, is_batch):
    """Return the reason these captures cannot be compared, if any."""
    if is_batch:
        if not all(
            row.get("profile") == batches.PROFILE
            and not row.keys()
            & {"request", "http", "projection", "sources", "fixtures"}
            and complete("jobs", row)
            and batches.consistent(row)
            for row in (left, right)
        ):
            return "missing or inconsistent batch evidence"
        if observation_key(left["batch"]) != observation_key(right["batch"]):
            return "different batch inputs"
    request = left.get("request")
    if not is_batch and (
        not isinstance(request, dict)
        or not request
        or observation_key(request) != observation_key(right.get("request"))
    ):
        return "missing or different request"
    if "profile" in left or "profile" in right:
        if reason := snapshot_gap(left, right):
            return reason
        if (
            not is_batch
            and left.get("profile") != snapshots.PROFILE
            and any(
                r.get("profile") not in ("mysql", "mysql+sources")
                for r in (left, right)
            )
        ):
            return "different or unsupported capture profiles"
        if left.get("projection", "sql") != right.get("projection", "sql"):
            return "different MySQL projections"
        if not valid_digest(left.get("initial")) or left["initial"] != right.get(
            "initial"
        ):
            return "missing or different initial database contents"
    elif any(key in record for record in (left, right) for key in EVIDENCE):
        return "missing capture profile"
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
    names = layer_names(left, right, required)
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
        return _compare_races(left, right, required, unknown)

    is_batch = any(
        "batch" in row or row.get("profile") == batches.PROFILE for row in (left, right)
    )
    if reason := _input_gap(left, right, is_batch):
        return unknown(reason)

    layers = {
        name: _compare_trials(left, right)
        if name == "sources"
        else assess_layer(name, left, right, required=required, is_batch=is_batch)
        for name in names
    }
    diagnostics, gaps = rails_diagnostics(left, right)
    if gaps:
        layers["rails"] = verdict([], gaps)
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


def variation(base, current):
    """Describe within-app changes. This never contributes to the verdict."""
    if "scenario" in base or (current and "scenario" in current):
        return {"reason": "concurrency trials use their own serial controls"}
    field = "batch" if "batch" in base else "request"
    if not current or not base.get(field) or not current.get(field):
        if field == "batch":
            return {"reason": "missing batch"}
        return {"reason": "missing request"}
    if (
        not valid_digest(base.get("initial"))
        or current.get("initial") != base["initial"]
    ):
        return {"reason": "missing or different initial database contents"}
    if current.get("projection") != base.get("projection"):
        return {"reason": "incompatible projections"}
    if reason := snapshot_gap(base, current):
        return {"reason": reason}
    if field == "batch" and any(
        not complete("jobs", record) or not batches.consistent(record)
        for record in (base, current)
    ):
        return {"reason": "incomplete batch evidence"}
    paths = list(changes(base[field], current[field], "/" + field))
    gaps = []
    for layer in layer_names(base, current):
        if layer == "sources":
            continue
        diff, reasons = compare_layer(layer, base, current)
        paths.extend(f"/{layer}{path}" for path in diff)
        if reasons:
            gaps.append(layer)
    return {"paths": paths, "unknown": gaps}
