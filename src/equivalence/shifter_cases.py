"""Count Shifter routes with a passing, independently checked HTTP example."""

from . import snapshots
from .flows import flows
from .model import Unsupported, require
from .shifter_case_paths import route_matchers, route_ordinal


def _observations(source, generated, contracts):
    cases = source.keys() | generated.keys() | contracts.keys()
    require(
        len(cases) <= 4096
        and all(isinstance(name, str) and name.strip() for name in cases),
        "invalid case names or count",
    )
    if not cases:
        return []
    try:
        # Compare the whole bundle at once to preserve cross-case ID checks.
        return flows(
            source, generated, required=("http", "state"), contracts=contracts or None
        )["observations"]
    except (
        Unsupported,
        ValueError,
        TypeError,
        LookupError,
        AttributeError,
        RecursionError,
    ):
        # Contract validation may mention private case labels and paths.
        raise Unsupported("invalid case evidence") from None


def _redirect_contract(spec):
    # A matching status and body cannot distinguish two different destinations.
    if spec["status"] not in (301, 302, 303, 307, 308):
        return True
    headers = snapshots.normalized_headers(spec.get("headers")) or {}
    targets = headers.get("location", [])
    return (
        len(targets) == 1
        and all(32 < ord(c) < 127 for c in targets[0])
        and bool(targets[0])
    )


def _passed(row, spec, left, right):
    request = left.get("request")
    return (
        row["result"] == "match"
        and row.get("contract", {}).get("result") == "match"
        and left.get("profile") == right.get("profile") == snapshots.PROFILE
        and "body" in spec
        and "status" in spec
        and 200 <= spec["status"] < 500
        and _redirect_contract(spec)
        and isinstance(request, dict)
        and (
            (
                request.get("method") in ("GET", "HEAD", "OPTIONS")
                and left.get("state") == {}
            )
            or "state" in spec
        )
    )


def _planned_cases(plan, evidence):
    # The expected cases live outside both recordings. A deleted test must
    # remain visible even when it disappears from both applications' runs.
    require(
        isinstance(plan, dict)
        and 0 < len(plan) <= 4096
        and all(
            isinstance(spec, dict) and {"request", "status", "body"} <= spec.keys()
            for spec in plan.values()
        ),
        "expected required requests and outcomes",
    )
    if evidence is None:
        evidence = {"source": {}, "generated": {}}
    require(
        isinstance(evidence, dict)
        and evidence.keys() == {"source", "generated"}
        and all(isinstance(rows, dict) for rows in evidence.values()),
        "expected two recordings without embedded contracts",
    )
    source = evidence["source"].keys()
    generated = evidence["generated"].keys()
    counts = {
        "missing_cases": len(plan.keys() - (source & generated)),
        "unplanned_cases": len((source | generated) - plan.keys()),
    }
    return {**evidence, "contracts": plan}, counts


def case_coverage(routes, evidence, *, plan=None):
    """Return only one-based route ordinals and counts, never requests or labels."""
    require(isinstance(routes, list) and len(routes) <= 4096, "invalid case routes")
    untested = set(range(1, len(routes) + 1))
    failed = unassigned = 0
    counts = {}
    if plan is not None:
        evidence, counts = _planned_cases(plan, evidence)
    if evidence is not None:
        require(
            isinstance(evidence, dict)
            and evidence.keys() == {"source", "generated", "contracts"}
            and all(
                isinstance(side, dict)
                and all(isinstance(case, dict) for case in side.values())
                for side in evidence.values()
            ),
            "invalid case bundle",
        )
        matchers = route_matchers(routes)
        source, generated, contracts = (
            evidence["source"],
            evidence["generated"],
            evidence["contracts"],
        )
        for row in _observations(source, generated, contracts):
            name = row["case"]
            left = source.get(name, {})
            right = generated.get(name, {})
            ordinal = route_ordinal(matchers, left.get("request"), right.get("request"))
            if ordinal is None:
                unassigned += 1
            spec = contracts.get(name, {})
            if not _passed(row, spec, left, right):
                failed += 1
            elif ordinal is not None and spec["status"] < 300:
                # Matching negative cases do not prove the positive path works.
                untested.discard(ordinal)
    return {
        **counts,
        "untested": sorted(untested),
        "failed_cases": failed,
        "unassigned_cases": unassigned,
    }
