"""Pair verified interventions and link their effects to Rails source candidates."""

from .interventions import assess
from .model import require
from .observation_json import observation_key


def paired_trials(left, right):
    """Match case IDs only after verifying the plans and repeated observations."""
    reports = [assess(bundle) for bundle in (left, right)]
    for key in ("spec", "initial", "changes"):
        require(
            observation_key(left[key]) == observation_key(right[key]),
            "incompatible intervention plans",
        )
    trials = [
        {row["case"]: row for row in [report["baseline"], *report["trials"]]}
        for report in reports
    ]
    return {case: _trial_pair(case, trials, (left, right)) for case in trials[0]}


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


def influence_edges(trial, spec, trace, static, baseline, current):
    """Link each affected field or SQL position to candidates for the same input."""
    name = _input_name(trial["source"], trace, spec)
    base_body, base_sites = baseline
    body, sites = current
    return {
        "measured_edges": _edges(trial, name, trace, (base_body, body)),
        "query_edges": _query_edges(trial, name, static, (base_sites, sites)),
    }
