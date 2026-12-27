"""Measure effects of single changes with a fresh fixture and a repeat per case."""

import re
from collections import Counter
from copy import deepcopy

from . import boundaries, contracts, flows, snapshots
from .generate import generate
from .model import Unsupported, require
from .observation_json import observation_key
from .state import fingerprint


def _field(initial, pointer):
    """Decode a JSON pointer to one existing leaf, including array indexes."""
    require(
        pointer.startswith("/") and not re.search(r"~(?![01])", pointer),
        "invalid source pointer",
    )
    path = []
    value = initial
    for token in pointer[1:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list):
            require(
                re.fullmatch(r"0|[1-9][0-9]{0,15}", key) and int(key) < len(value),
                "invalid array index",
            )
            key = int(key)
        else:
            require(isinstance(value, dict) and key in value, "unknown source field")
        path.append(key)
        value = value[key]
    require(not isinstance(value, (list, dict)), "select one scalar source")
    # State effects below are projected per column. A nested edit inside a
    # JSON column could look like a write to another part of that column.
    require(path[0] != "tables" or len(path) == 4, "select one scalar table column")
    return path, value


def _variant(initial, path, value):
    """Copy the path separately in case two keys refer to the same object."""
    variant = initial.copy()
    item = variant
    for key in path[:-1]:
        item[key] = item[key].copy()
        item = item[key]
    item[path[-1]] = value
    return variant


def _names(mapping):
    return isinstance(mapping, dict) and all(
        isinstance(k, str) and k.strip() for k in mapping
    )


def cases(spec, initial, changes):
    """Yield (case ID, source, request, fixture), with the control first.

    Use a generate spec and a mapping of JSON pointers to alternative scalars.
    Tables use /tables/{table}/{row}/{column}. Redis and search fixtures can
    contain nested objects and arrays. max_cases covers the whole plan.
    """
    require(
        isinstance(spec, dict)
        and contracts.valid_request(spec.get("request"))
        and all(_names(spec.get(k, {})) for k in ("query", "path", "body")),
        "expected a request specification",
    )
    require(
        isinstance(initial, dict)
        and initial.keys() <= {"tables", "redis", "search"}
        and initial.get("tables")
        and all(_names(values) for values in initial.values())
        and all(
            _names(table) and all(_names(row) and row for row in table.values())
            for table in initial["tables"].values()
        ),
        "expected tables and optional service fixtures",
    )
    # Detect non-finite fixture values before invoking a trusted driver.
    observation_key(initial)
    limit = spec.get("max_cases", 256)
    require(type(limit) is int and 2 <= limit <= 4096, "invalid intervention budget")
    if spec.keys() <= {"request", "max_cases"}:
        requests = {"0 baseline": spec["request"]}
    else:
        requests = generate(spec, singles_only=True)
    require(_names(changes) and len(changes) <= limit, "invalid fixture changes")
    variants = []
    for pointer, values in sorted(changes.items()):
        path, previous = _field(initial, pointer)
        require(
            isinstance(values, list)
            and values
            and len(requests) + len(variants) + len(values) <= limit,
            "expected nonempty alternatives within max_cases",
        )
        seen = {observation_key(previous)}
        for value in values:
            require(
                value is None or type(value) in (int, str, bool, float),
                "expected a scalar alternative",
            )
            key = observation_key(value)
            require(key not in seen, "unchanged or repeated source value")
            seen.add(key)
            variants.append((pointer, path, value))
    require(len(requests) > 1 or variants, "no changes to test")
    require(
        len({observation_key(r) for r in requests.values()}) == len(requests),
        "duplicate generated requests",
    )

    baseline = next(iter(requests.values()))
    for i, (name, request) in enumerate(requests.items()):
        yield str(i), name.partition(" ")[2], deepcopy(request), deepcopy(initial)
    for i, (pointer, path, value) in enumerate(variants, len(requests)):
        yield (
            str(i),
            pointer,
            deepcopy(baseline),
            deepcopy(_variant(initial, path, value)),
        )


def collect(spec, initial, changes, capture):
    """Run a trusted callback twice per plan entry. Store private replay evidence.

    capture(request, initial) must reset an isolated fixture, independently
    read the actual initial values, execute the request, and return that
    before-image and a raw mysql or http+state flow record. This function never
    connects to an application or applies edits to an external database.
    """
    plan = deepcopy({"spec": spec, "initial": initial, "changes": changes})
    samples = {}
    for key, _, request, fixture in cases(**plan):
        pair = samples[key] = []
        for _ in range(2):
            before, record = capture(deepcopy(request), deepcopy(fixture))
            pair.append(deepcopy({"before": before, "record": record}))
    return {**plan, "samples": samples}


def _writes(rows, state):
    """Check delta continuity, keeping only inserted, deleted or changed values."""
    require(contracts.valid_state(state), "invalid state delta")
    result = {}
    for table, updates in state.items():
        require(table in rows, "state outside fixture")
        result[table] = {}
        for key, update in updates.items():
            before, after = update["before"], update["after"]
            require(
                observation_key(rows[table].get(key)) == observation_key(before),
                "conflicting row before change",
            )
            if after is None:
                del rows[table][key]
            else:
                rows[table][key] = after
            if before is not None and after is not None:
                require(before.keys() == after.keys(), "inconsistent columns")
                # A changed fixture value can travel unchanged through an
                # unrelated update to the same row. Exclude that carryover.
                after = {
                    k: v
                    for k, v in after.items()
                    if observation_key(v) != observation_key(before[k])
                }
            result[table][key] = {"after": after}
    return result


def _job_writes(jobs, tables, final):
    """Replay each row change against the independently observed fixture."""
    boundaries.validate_jobs(jobs)
    current = {name: rows.copy() for name, rows in tables.items()}
    jobs["foreground"] = _writes(current, jobs["foreground"])
    for event in jobs["events"]:
        event["state"] = _writes(current, event["state"])
    require(
        observation_key(current) == observation_key(final),
        "inconsistent job effects",
    )


def _stable(pair, request, fixture):
    require(isinstance(pair, list) and len(pair) == 2, "missing repeat")
    tables = fixture["tables"]
    digest = fingerprint(tables)
    for sample in pair:
        require(
            isinstance(sample, dict)
            and observation_key(sample.get("before")) == observation_key(fixture),
            "missing or different fixture",
        )
        row = sample.get("record")
        require(
            isinstance(row, dict)
            and row.get("profile") in (snapshots.PROFILE, "mysql")
            and row.get("projection", "sql") == "sql"
            and not row.keys() & {"sources", "fixtures", "batch", "scenario", "races"},
            "expected a raw mysql or http+state capture",
        )
        require(
            row.get("initial") == digest
            and observation_key(row.get("request")) == observation_key(request),
            "missing or mismatched capture",
        )

    first, second = [s["record"] for s in pair]
    repeat = flows.compare_case(first, second)
    require(repeat["result"] == "match", "unstable or incomplete observations")
    scope = snapshots.scope(first)
    if scope:
        require(
            scope.keys() == tables.keys()
            and all(
                row.keys() == scope[name]
                for name, rows in tables.items()
                for row in rows.values()
            ),
            "fixture outside snapshot scope",
        )
    else:
        boundaries.validate_calls(first)
    schema = (first["profile"], scope, first.get("selection"))
    observed = first.copy()
    final = {name: rows.copy() for name, rows in tables.items()}
    observed["state"] = _writes(final, first["state"])
    if "jobs" in observed:
        observed["jobs"] = deepcopy(first["jobs"])
        _job_writes(observed["jobs"], tables, final)
    return schema, repeat["layers"].keys(), observed


def _influence(baseline, trial):
    schema, layers, base = baseline
    other_schema, other_layers, other = trial
    require(
        schema == other_schema and layers == other_layers,
        "incompatible observation scope",
    )
    influence = {}
    for layer in layers:
        if layer == "state":
            paths = list(flows.changes(base[layer], other[layer]))
        else:
            # Match the flow comparator's header and publication semantics
            # without asking it to accept deliberately different starts.
            paths, gaps = flows.compare_layer(layer, base, other)
            require(not gaps, f"incomplete {layer} observations")
        if paths:
            influence[layer] = paths
    return influence


def assess(bundle):
    """Regenerate the plan offline. No change observed applies only to these values."""
    require(
        isinstance(bundle, dict)
        and bundle.keys() == {"spec", "initial", "changes", "samples"}
        and isinstance(bundle["samples"], dict),
        "expected intervention evidence",
    )
    samples = bundle["samples"]
    baseline = None
    trials = []
    for key, source, request, fixture in cases(
        bundle["spec"], bundle["initial"], bundle["changes"]
    ):
        row = {"case": key, "source": source, "result": "unknown"}
        try:
            measured = _stable(samples.get(key), request, fixture)
            if key == "0":
                baseline = measured
                row["result"] = "stable"
            else:
                require(baseline is not None, "missing stable baseline")
                paths = _influence(baseline, measured)
                row.update(result="changed" if paths else "unchanged", influence=paths)
        except Unsupported as exc:
            row["reason"] = str(exc)
        if key == "0":
            control = row
        else:
            trials.append(row)
    require(
        samples.keys() <= {"0", *(row["case"] for row in trials)},
        "unexpected intervention sample",
    )
    counts = Counter(row["result"] for row in trials)
    return {
        "result": "unknown" if counts["unknown"] else "observed",
        "baseline": control,
        "trials": trials,
        "counts": dict(counts),
    }
