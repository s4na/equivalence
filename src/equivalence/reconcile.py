"""Separate runtime differences, source coverage gaps and controlled influences."""

from collections import Counter

from . import go_boundaries
from .boundaries import coverage, rails_candidates, validate
from .flows import ALL_LAYERS, compare_case
from .inventory import route_pattern
from .model import require
from .rails_trace import trace_rails
from .reconcile_dispatch import Dispatch
from .reconcile_trials import influence_edges, paired_trials


def _verdict(runtime_result, candidates, sides, row):
    """Coverage gaps can weaken a match but cannot erase an observed difference."""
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
    return "unknown" if runtime_result == "match" and incomplete else runtime_result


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
    dispatch = Dispatch(rails, route, wrappers, candidates[1].overlaps)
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
        if reason := dispatch.mismatch(pair):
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
        row["result"] = _verdict(runtime["result"], candidates, sides, row)
        rows.append(row)
    return {
        "version": 1,
        "scope": "Recorded observations and source candidates only. Unobserved candidates may be conditional or lazy.",
        "route": route,
        "source_gaps": {"rails": candidates[0].gaps, "go": candidates[1].gaps},
        "observations": rows,
        "counts": dict(Counter(row["result"] for row in rows)),
    }
