"""Compare all response paths for the shared, explicitly reported input domain."""

from collections import Counter
from pathlib import Path

import z3

from .discovery import discover
from .link import verify_rails as inspect_bindings
from .lower import Lower
from .model import Unsupported, require
from .route_keys import parse_endpoint


def domain(graphs):
    keys = sorted(set().union(*(g.inputs for g in graphs)))
    ranges = {}
    for name in keys:
        limits = [g.inputs[name] for g in graphs if g.inputs.get(name)]
        if limits:
            ranges[name] = [
                max(low for low, _ in limits),
                min(high for _, high in limits),
            ]
        else:
            ranges[name] = None
    return ranges


def different(a, b):
    if a.status != b.status or a.fields.keys() != b.fields.keys():
        return z3.BoolVal(True)
    terms = []
    for name, v in a.fields.items():
        other = b.fields[name]
        if v.value.sort() != other.value.sort():
            return z3.BoolVal(True)
        terms.append(v.value != other.value)
    return z3.Or(*terms)


def prove(graphs, ranges):
    solver = z3.Solver()
    solver.set(timeout=2500)
    for name, bounds in ranges.items():
        if bounds:
            if bounds[0] > bounds[1]:
                return {"result": "unknown", "reason": "empty shared domain"}
            solver.add(z3.Int(name) >= bounds[0], z3.Int(name) <= bounds[1])
    left, right = graphs
    for graph in graphs:
        # An absent exit would otherwise drop that input from the product.
        complete = z3.Or(*(guard for guard, _ in graph.exits))
        if solver.check(z3.Not(complete)) != z3.unsat:
            return {"result": "unknown", "reason": "unverified response coverage"}
    solver.add(
        z3.Or(
            *[
                z3.And(a, b, different(x, y))
                for a, x in left.exits
                for b, y in right.exits
            ]
        )
    )
    answer = solver.check()
    if answer == z3.unsat:
        return {"result": "equivalent"}
    if answer != z3.sat:
        return {"result": "unknown", "reason": "solver inconclusive"}
    model = solver.model()
    witness = {
        k: model.eval(z3.Int(k), model_completion=True).as_long() for k in ranges
    }
    return {"result": "different", "witness": witness}


def expression_nodes(roots):
    """Visit each node of a shared Z3 expression graph only once."""
    todo = list(roots)
    seen = set()
    while todo:
        term = todo.pop()
        if term.get_id() not in seen:
            seen.add(term.get_id())
            yield term
            todo.extend(term.children())


def probe_thresholds(ranges, graphs):
    exits = [exit_ for graph in graphs for exit_ in graph.exits]
    # Fold signed constants such as 0 - 7 before collecting guard hints.
    guards = expression_nodes(z3.simplify(guard) for guard, _ in exits)
    literals = {term.as_long() for term in guards if z3.is_int_value(term)}
    thresholds = {key: literals.copy() for key in ranges}
    # A comparison can appear directly in a JSON field or inside a helper's
    # conditional result. Ignore ordinary arithmetic constants in the payload.
    roots = [z3.simplify(v.value) for _, reply in exits for v in reply.fields.values()]
    inputs = {z3.Int(key): key for key in ranges}
    for term in expression_nodes(roots):
        if not z3.is_bool(term) or term.num_args() != 2:
            continue
        a, b = term.children()
        if z3.is_int_value(a):
            a, b = b, a
        if a in inputs and z3.is_int_value(b):
            thresholds[inputs[a]].add(b.as_long())
    return thresholds


def probes(ranges, graphs, witness=None):
    """Vary one input at a time, plus the solver witness."""
    samples = []

    def add(case):
        if len(samples) < 32 and case not in samples:
            samples.append(case)

    if witness is not None:
        add(witness)
    base = dict.fromkeys(ranges, 0)
    add(base)
    thresholds = probe_thresholds(ranges, graphs)
    for key, bounds in ranges.items():
        constants = {-1, 0, 1}
        if bounds:
            constants.update(bounds)
        for n in thresholds[key]:
            constants.update((n - 1, n, n + 1))
        for v in sorted(constants, key=abs):
            if not bounds or bounds[0] <= v <= bounds[1]:
                add({**base, key: v})
    return samples


def check(label, groups):
    row = {"endpoint": label, "result": "unknown"}
    if any(len(entries) != 1 for entries in groups):
        row["reason"] = "missing or ambiguous route"
        return row
    if not all(items[0].active for items in groups):
        row["reason"] = "unverified route activation"
        return row
    if any(items[0].overlaps for items in groups):
        row["reason"] = "overlapping route patterns"
        return row
    try:
        graphs = [Lower(items[0]).lower() for items in groups]
        ranges = domain(graphs)
        row["inputs"] = ranges
        row["paths"] = [len(g.exits) for g in graphs]
        row["calls"] = [g.calls for g in graphs]
        row.update(prove(graphs, ranges))
        row["probes"] = probes(ranges, graphs, row.get("witness"))
    except Unsupported as exc:
        row["reason"] = str(exc)
    except (RecursionError, z3.Z3Exception):
        row["reason"] = "translation or solver limit"
    return row


def verify_side(root, index, chosen, rows, side):
    selected = []
    entries = []
    for key, row in zip(chosen, rows, strict=True):
        if row["result"] == "unknown":
            continue
        ep = index[key][0]
        if ep.language != "ruby":
            continue
        names = {ep.handler} | {name for _, name in row["calls"][side]}
        entries.append(
            {
                "label": ep.label,
                "handler": ep.handler,
                "definitions": {
                    name: ep.locations[ep.functions[name][0]] for name in names
                },
            }
        )
        selected.append(row)
    if not selected:
        return
    for row, reason in zip(selected, inspect_bindings(root, entries), strict=True):
        if reason:
            row.pop("witness", None)
            row.pop("probes", None)
            row.update(result="unknown", reason=reason)
        else:
            row.setdefault("rails_verified", []).append(["left", "right"][side])


def compare(left, right, endpoints=(), *, verify_rails=False):
    """Run static comparison. Only verify_rails opts into booting Rails test apps."""
    a, b = discover(Path(left)), discover(Path(right))
    chosen = {}
    for item in endpoints:
        chosen.setdefault(parse_endpoint(item), item.strip())
    if not chosen:
        chosen = {k: (a.get(k) or b[k])[0].label for k in sorted(a.keys() | b.keys())}
    require(chosen, "no supported literal routes found")
    rows = [check(label, (a.get(k, []), b.get(k, []))) for k, label in chosen.items()]
    if verify_rails:
        verify_side(Path(left), a, chosen, rows, 0)
        verify_side(Path(right), b, chosen, rows, 1)
    return {
        "version": 1,
        "scope": "modeled status and JSON on shared decimal inputs",
        "counts": dict(Counter(item["result"] for item in rows)),
        "endpoints": rows,
    }
