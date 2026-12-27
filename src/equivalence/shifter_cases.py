"""Count Shifter routes with a passing, independently checked HTTP example."""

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


def _passed(row, spec, request):
    return (
        row["result"] == "match"
        and row.get("contract", {}).get("result") == "match"
        and "body" in spec
        and "status" in spec
        and 200 <= spec["status"] < 500
        and isinstance(request, dict)
        and (request.get("method") in ("GET", "HEAD", "OPTIONS") or "state" in spec)
    )


def case_coverage(routes, evidence):
    """Return only one-based route ordinals and counts, never requests or labels."""
    require(isinstance(routes, list) and len(routes) <= 4096, "invalid case routes")
    untested = set(range(1, len(routes) + 1))
    failed = unassigned = 0
    if evidence is not None:
        require(
            isinstance(evidence, dict)
            and evidence.keys() == {"source", "generated", "contracts"}
            and all(isinstance(side, dict) for side in evidence.values()),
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
            left = source.get(name, {}).get("request")
            right = generated.get(name, {}).get("request")
            ordinal = route_ordinal(matchers, left, right)
            if ordinal is None:
                unassigned += 1
            spec = contracts.get(name, {})
            if not _passed(row, spec, left):
                failed += 1
            elif ordinal is not None and spec["status"] < 300:
                # Matching negative cases do not prove the positive path works.
                untested.discard(ordinal)
    return {
        "untested": sorted(untested),
        "failed_cases": failed,
        "unassigned_cases": unassigned,
    }
