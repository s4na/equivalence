"""Separate runtime differences, source coverage gaps and controlled influences."""

from collections import Counter
from functools import lru_cache

from . import go_boundaries, snapshots
from .boundaries import coverage, rails_candidates, validate
from .contracts import valid_request, valid_state
from .flows import ALL_LAYERS, compare_case
from .inventory import route_pattern
from .model import Unsupported, require
from .rails_routes import resolve_route
from .rails_trace import trace_rails
from .reconcile_trials import influence_edges, paired_trials
from .runtime import observation_key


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
    assessed = paired_trials(left, right) if trials else None
    cases = list(assessed) if trials else sorted(left.keys() | right.keys())
    require(
        0 < len(cases) <= 4096 and all(isinstance(k, str) and k for k in cases),
        "expected up to 4096 named cases",
    )
    rows = []
    baseline = None
    for case in cases:
        if trials:
            pair, controls = assessed[case]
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
            row.update(
                influence_edges(
                    controls[0], left["spec"], trace, candidates[0], baseline, current
                )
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
