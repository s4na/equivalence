"""Separate runtime differences, source coverage gaps and controlled influences."""

from collections import Counter
from functools import lru_cache

from . import go_boundaries, snapshots
from .boundaries import coverage, rails_candidates, validate
from .contracts import valid_request, valid_state
from .flows import ALL_LAYERS, compare_case
from .interventions import assess
from .inventory import route_pattern
from .model import Unsupported, require
from .rails_routes import resolve_route
from .rails_trace import trace_rails
from .runtime import observation_key


def _trials(left, right):
    reports = [assess(bundle) for bundle in (left, right)]
    for key in ("spec", "initial", "changes"):
        require(
            observation_key(left[key]) == observation_key(right[key]),
            "incompatible intervention plans",
        )
    return [
        {row["case"]: row for row in [report["baseline"], *report["trials"]]}
        for report in reports
    ]


def _trial_pair(case, trials, bundles):
    rows = [report[case] for report in trials]
    if any(row["result"] == "unknown" for row in rows):
        return None, rows
    return [b["samples"][case][0]["record"] for b in bundles], rows


def _shape(path, body):
    """Only an array index becomes a wildcard. A numeric key stays literal."""
    shape = []
    for token in path.split("/")[1:]:
        key = token.replace("~1", "/").replace("~0", "~")
        if (
            isinstance(body, list)
            and key.isascii()
            and key.isdigit()
            and len(key) < 16
            and int(key) < len(body)
        ):
            shape.append("*")
            body = body[int(key)]
        elif isinstance(body, dict) and key != "*" and key in body:
            shape.append(token)
            body = body[key]
        else:
            return None
    return "/" + "/".join(shape)


def _input_name(source, trace, spec):
    if source == "baseline" or source.startswith("/"):
        return None
    section, _, name = source.partition(".")
    if section == "path":
        parts = spec["request"]["path"].split("/")
        route = trace["route"]["pattern"].split(" ", 1)[1].split("/")
        if len(parts) != len(route) or parts.count("{" + name + "}") != 1:
            return None
        slot = route[parts.index("{" + name + "}")]
        if not slot.startswith(":"):
            return None
        name = slot[1:]
    return "@" + name if name.startswith("@") else name


def _edges(trial, name, trace, bodies):
    """Compare measured request influence to value and guard candidates separately."""
    if name is None:
        return []
    edges = []
    for path in trial["influence"].get("http", []):
        if not path.startswith("/body/"):
            continue
        field = path.removeprefix("/body")
        shapes = {_shape(field, body) for body in bodies} - {None}
        roles = set()
        for item in trace["outputs"]:
            if shapes == {item["field"]}:
                if name in item["inputs"]:
                    roles.add("value")
                if name in item["guard_inputs"]:
                    roles.add("guard")
                if name in item["paths"]:
                    roles.add("via_query")
        edges.append(
            {"source": trial["source"], "field": field, "candidates": sorted(roles)}
        )
    return edges


def _query_edges(trial, name, static, projections):
    """A changed statement position is evidence of a changed stream, not a bind proof."""
    if name is None:
        return []
    paths = set(trial["influence"].get("mysql", []))
    edges = []
    for phase, sites in zip(("baseline", "trial"), projections, strict=True):
        for op, positions in sorted(sites.items()):
            if op.layer != "mysql":
                continue
            for pos in positions:
                if f"/statements/{pos}" not in paths:
                    continue
                witnesses = sorted(
                    {
                        site["location"]
                        for site in static.sites.get(op, [])
                        if name in site["inputs"]
                    }
                )
                edges.append(
                    {
                        "source": trial["source"],
                        "phase": phase,
                        "call": pos,
                        **op.describe(),
                        "candidates": witnesses,
                    }
                )
    return edges


def _aligned(route, pair, resolve, overlaps):
    if not all(
        isinstance(record, dict)
        and record.get("profile") in ("mysql", "http+state")
        and record.get("projection", "sql") == "sql"
        and not record.keys() & {"scenario", "races", "batch", "fixtures", "sources"}
        and isinstance(record.get("issues", {}), dict)
        and record.get("issues", {}).keys() <= set(ALL_LAYERS)
        for record in pair
    ):
        return "missing or unsupported capture"
    request = pair[0].get("request")
    if not valid_request(request) or observation_key(request) != observation_key(
        pair[1].get("request")
    ):
        return "missing or different request"
    url = request["path"].partition("?")[0]
    if (
        any(s in url for s in ("#", "\\", "//", "{", "}"))
        or " " in url
        or any(p.startswith(":") or p in (".", "..") for p in url.split("/"))
    ):
        return "unsupported concrete request"
    try:
        matched = resolve(request["method"] + " " + url)
    except Unsupported:
        return "unresolved concrete request"
    if matched != route or "possible_shadow_line" in matched:
        return "request dispatch does not identify the selected action"
    if go_boundaries.ambiguous(request, overlaps):
        return "ambiguous Go dispatch"
    if all(valid_state(row.get("state")) for row in pair) and not snapshots.same_start(
        pair[0]["state"], pair[1]["state"]
    ):
        return "conflicting initial rows"
    return None


def _unassessed(case, reason, controls):
    return {"case": case, "result": "unknown", "reason": reason, "trials": controls}


def reconcile(
    rails,
    go,
    endpoint,
    left,
    right,
    *,
    tables=None,
    required=(),
    trials=False,
    wrappers=(),
):
    """Read application sources and saved observations. Never invoke either app."""
    require(set(required) <= set(ALL_LAYERS), "unknown layer")
    require(
        all(isinstance(side, dict) and side for side in (left, right)),
        "expected nonempty capture sets",
    )
    tables = tables or {}
    trace = trace_rails(rails, endpoint, wrappers=wrappers)
    route = trace["route"]
    require(route is not None, "unresolved Rails endpoint")
    method, pattern = route["pattern"].split(" ", 1)
    key, _ = route_pattern(method, pattern, "ruby")
    candidates = [rails_candidates(trace, tables), go_boundaries.go_candidates(go, key)]
    resolve = lru_cache(maxsize=512)(
        lambda label: resolve_route(rails, label, wrappers)
    )
    assessed = _trials(left, right) if trials else None
    cases = list(assessed[0]) if trials else sorted(left.keys() | right.keys())
    require(
        0 < len(cases) <= 4096 and all(isinstance(k, str) and k for k in cases),
        "expected up to 4096 named cases",
    )
    rows = []
    baseline = None
    for case in cases:
        if trials:
            pair, controls = _trial_pair(case, assessed, (left, right))
            if pair is None:
                rows.append(_unassessed(case, "unverified intervention", controls))
                continue
        else:
            pair = [left.get(case), right.get(case)]
            controls = []
        if trials and case != "0" and baseline is None:
            rows.append(_unassessed(case, "unverified baseline dispatch", []))
            continue
        if reason := _aligned(route, pair, resolve, candidates[1].overlaps):
            rows.append(_unassessed(case, reason, []))
            continue
        checked, projections = zip(
            *(
                validate(record, compare_case(record, record)["layers"])
                for record in pair
            ),
            strict=True,
        )
        runtime = compare_case(*checked, required=required)
        if not runtime["layers"]:
            rows.append(_unassessed(case, runtime["reason"], controls))
            continue
        sides = [
            coverage(static, projection)
            for static, projection in zip(candidates, projections, strict=True)
        ]
        row = {"case": case, "runtime": runtime, "rails": sides[0], "go": sides[1]}
        if controls:
            row["trials"] = controls
            current = pair[0]["http"]["body"], projections[0][0]
            if case == "0":
                baseline = current
            name = _input_name(controls[0]["source"], trace, left["spec"])
            row["measured_edges"] = _edges(
                controls[0], name, trace, (baseline[0], current[0])
            )
            row["query_edges"] = _query_edges(
                controls[0], name, candidates[0], (baseline[1], current[1])
            )
        incomplete = (
            any(c.gaps for c in candidates)
            or any(
                side["gaps"] or side["coverage"].keys() & {"unmeasured", "runtime_only"}
                for side in sides
            )
            or any(
                not edge["candidates"]
                for key in ("measured_edges", "query_edges")
                for edge in row.get(key, [])
            )
        )
        row["result"] = (
            "unknown"
            if runtime["result"] == "match" and incomplete
            else runtime["result"]
        )
        rows.append(row)
    return {
        "version": 1,
        "scope": "Recorded observations and source candidates only. Unobserved candidates may be conditional or lazy.",
        "route": route,
        "source_gaps": {"rails": candidates[0].gaps, "go": candidates[1].gaps},
        "observations": rows,
        "counts": dict(Counter(row["result"] for row in rows)),
    }
