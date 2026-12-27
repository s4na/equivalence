"""Count registered endpoints and partial flow plans after file reproduction."""

from collections import Counter

from .model import require
from .shifter_bindings import registered_assignments


def _flow_claims(manifest, origin):
    """Older projects have no flow report. An empty report is separate evidence."""
    parts = manifest.get("parts", {})
    require(isinstance(parts, dict), "invalid project parts")
    if "flows" not in parts:
        return None

    component = parts["flows"]
    report = component.get("report") if isinstance(component, dict) else None
    plans = report.get("flows") if isinstance(report, dict) else None
    require(isinstance(plans, list), "invalid flow report")
    converted = component.get("converted", len(plans))
    require(
        type(converted) is int and converted == len(plans), "inconsistent flow count"
    )

    claims = Counter()
    for plan in plans:
        require(isinstance(plan, dict), "invalid flow plan")
        if origin == "go":
            require("bindings" not in plan, "unexpected Go flow bindings")
            bindings = [plan.get("binding")]
        else:
            bindings = plan.get("bindings")
            require(
                "binding" not in plan and isinstance(bindings, list) and bindings,
                "invalid Rails flow bindings",
            )
        for binding in bindings:
            require(
                isinstance(binding, list)
                and len(binding) == 3
                and all(isinstance(value, str) and value for value in binding),
                "invalid flow binding",
            )
            claims[tuple(binding)] += 1
    return claims


def _count_flows(claims, routes, assignments, patterns):
    # The tables already agree in order. Match the original path and target
    # exactly, using the normalized pattern only to exclude ambiguous dispatch.
    total = 0
    for route, (pattern, _, endpoint) in zip(routes, assignments, strict=True):
        if endpoint is None and patterns[pattern] == 1:
            key = (route["method"], route["path"], route["target"])
            if claims[key] == 1:
                total += 1
    return total


def project_coverage(directory, manifest):
    """Return counts and any reason the registered routes remain unverified."""
    application = manifest.get("application")
    target = manifest["target"]
    require(
        isinstance(application, dict)
        and application.get("origin") == ("rails" if target == "to-go" else "go"),
        "missing application plan or inconsistent direction",
    )
    assignments = registered_assignments(
        directory, {**application, "target": target}, partial=True
    )
    endpoints = sum(endpoint is not None for _, _, endpoint in assignments)
    coverage = {
        "routes": len(assignments),
        "endpoints": endpoints,
        "manual": len(assignments) - endpoints,
        "issues": len(application["issues"]),
    }
    patterns = Counter(key for key, _, _ in assignments)
    claims = _flow_claims(manifest, application["origin"])
    if claims is not None:
        matched = _count_flows(claims, application["routes"], assignments, patterns)
        coverage.update(flow_routes=matched, remaining=coverage["manual"] - matched)

    repeated = [count for count in patterns.values() if count > 1]
    if repeated:
        coverage["ambiguous_patterns"] = len(repeated)
        coverage["ambiguous_routes"] = sum(repeated)
        return coverage, "ambiguous generated route"
    if claims is not None and coverage["flow_routes"] != claims.total():
        return coverage, "unresolved partial flow bindings"
    if coverage["manual"] or coverage["issues"]:
        return coverage, "manual routes or unresolved application issues"
    return coverage, None
