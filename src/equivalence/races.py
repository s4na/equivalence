"""Validate checkpoint trials and compare each outcome to *one* serial history."""

import re
from itertools import permutations

from . import race_scope, service_state
from .batches import _net_state, descriptor
from .observation_json import observation_key
from .sql import analyze

PROFILE = "mysql+races"
SERVICE_PROFILE = "services+races"


def valid_scenario(spec):
    if not isinstance(spec, dict) or spec.keys() - {
        "jobs",
        "checkpoints",
        "trials",
        "targets",
        "mysql",
    }:
        return False
    if spec.keys() & {"targets", "mysql"} and not (
        service_state.valid_targets(spec.get("targets"))
        and type(spec.get("mysql")) is bool
    ):
        return False
    jobs, stops, count = (
        spec.get("jobs"),
        spec.get("checkpoints"),
        spec.get("trials", 2),
    )
    return (
        isinstance(jobs, list)
        and 2 <= len(jobs) <= 3
        and all(descriptor(job) for job in jobs)
        and isinstance(stops, list)
        and 1 <= len(stops) <= 16
        and all(isinstance(name, str) and name.strip() for name in stops)
        and len(set(stops)) == len(stops)
        and type(count) is int
        and 2 <= count <= 20
    )


def controls(scenario):
    return [list(p) for p in permutations(range(len(scenario["jobs"])))] * 2


def _complete(event, stops, targets):
    required = {
        "status",
        "attempts",
        "result",
        "mysql",
        "checkpoints",
    }
    if targets:
        required.add("services")
    if not isinstance(event, dict) or event.keys() != required:
        return False
    sql = event["mysql"]
    return (
        event["status"] in ("completed", "failed")
        and type(event["attempts"]) is int
        and event["attempts"] > 0
        and event["checkpoints"] == stops
        and isinstance(sql, dict)
        and isinstance(sql.get("statements"), list)
        and (bool(sql["statements"]) or bool(targets))
        and all(isinstance(s, str) and s.strip() for s in sql["statements"])
        and isinstance(sql.get("effects"), list)
        and observation_key(sql["effects"])
        == observation_key(
            analyze([{"sql": s, "args": []} for s in sql["statements"]])["effects"]
        )
    )


def _check_services(trial, spec, originals):
    targets = spec["targets"]
    states = trial["services"]
    if not isinstance(states, dict) or states.keys() != targets.keys():
        raise ValueError("missing service snapshots")
    for layer, names in targets.items():
        pair = states[layer]
        if not (
            isinstance(pair, dict)
            and pair.keys() == {"before", "after"}
            and all(
                service_state.valid_snapshot(layer, names, v) for v in pair.values()
            )
        ):
            raise ValueError("invalid service snapshot")
        before = observation_key(pair["before"])
        if originals.setdefault(layer, before) != before:
            raise ValueError("inconsistent service fixture")

    seen = {layer: set() for layer in targets}
    written = {layer: set() for layer in targets}
    for event in trial["events"]:
        logs = event["services"]
        if not isinstance(logs, dict) or logs.keys() != targets.keys():
            raise ValueError("missing job service trace")
        for layer, names in targets.items():
            keys, writes = race_scope.observed(layer, logs[layer], names)
            seen[layer].update(keys)
            written[layer].update(writes)
        if not any(logs.values()) and not event["mysql"]["statements"]:
            raise ValueError("no observed work for job")
    if any(seen[layer] != set(names) for layer, names in targets.items()):
        raise ValueError("unobserved service target")
    for layer, names in targets.items():
        pair = states[layer]
        for name in set(names) - written[layer]:
            if observation_key(pair["before"][name]) != observation_key(
                pair["after"][name]
            ):
                raise ValueError("service changed without an observed write")
    sql = any(e["mysql"]["statements"] for e in trial["events"])
    if sql != spec["mysql"] or (not sql and trial["state"]):
        raise ValueError("inconsistent MySQL coverage")


def check_trial(trial, spec, initial, order, originals):
    targets = spec.get("targets")
    required = {"initial", "state", "events"}
    if order:
        required.add("order")
    if targets:
        required.add("services")
    if not (
        isinstance(trial, dict)
        and trial.keys() == required
        and observation_key(trial.get("order")) == observation_key(order)
        and isinstance(trial.get("initial"), str)
        and re.fullmatch("[0-9a-f]{64}", trial["initial"])
        and (initial is None or trial["initial"] == initial)
        and isinstance(trial.get("state"), dict)
        and isinstance(trial.get("events"), list)
        and len(trial["events"]) == len(spec["jobs"])
        and all(_complete(e, spec["checkpoints"], targets) for e in trial["events"])
    ):
        raise ValueError("incomplete trial or different starting data")
    _net_state([trial])  # Check that each changed row has a before and after value.
    if targets:
        _check_services(trial, spec, originals)
    for table, rows in trial["state"].items():
        for key, change in rows.items():
            original = observation_key(change["before"])
            prior = originals.setdefault((table, key), original)
            if prior != original:
                raise ValueError("inconsistent starting row")
    if order and any(event["status"] != "completed" for event in trial["events"]):
        raise ValueError("failed serial control")


def _differences(control, trial):
    # A successful retry can serialize. Keep the retry count and SQL in the
    # trace, but use observable outcomes to decide whether work was lost.
    changed = []
    if observation_key(control["state"]) != observation_key(trial["state"]):
        changed.append("/state")
    for layer in sorted(control.get("services", {})):
        for name, value in control["services"][layer]["after"].items():
            if observation_key(value) != observation_key(
                trial["services"][layer]["after"][name]
            ):
                pointer = name.replace("~", "~0").replace("/", "~1")
                changed.append(f"/services/{layer}/after/{pointer}")
    for i, (a, b) in enumerate(zip(control["events"], trial["events"], strict=True)):
        for key in ("status", "result"):
            if observation_key(a[key]) != observation_key(b[key]):
                changed.append(f"/events/{i}/{key}")
    return changed


def assess(scenario, serial, parallel, *, partial=False):
    """Require two stable controls for every order and full barrier evidence."""
    if not valid_scenario(scenario):
        raise ValueError("invalid concurrent jobs")
    orders = controls(scenario)
    if not (
        isinstance(serial, list)
        and len(serial) == len(orders)
        and isinstance(parallel, list)
        and (
            len(parallel) == scenario.get("trials", 2)
            or partial
            and 0 < len(parallel) < scenario.get("trials", 2)
        )
    ):
        raise ValueError("missing serial or parallel trials")
    initial, references, originals = None, {}, {}
    for trial, order in zip(serial, orders, strict=True):
        check_trial(trial, scenario, initial, order, originals)
        initial = trial["initial"]
        reference = references.setdefault(tuple(order), trial)
        if observation_key(reference) != observation_key(trial):
            raise ValueError("unstable serial control")

    conflicts = []
    for index, trial in enumerate(parallel):
        check_trial(trial, scenario, initial, None, originals)
        exclusions = []
        for control in references.values():
            paths = _differences(control, trial)
            if not paths:
                break
            exclusions.append({"order": control["order"], "paths": paths})
        else:
            conflicts.append({"trial": index, "excluded": exclusions})
    if partial and not conflicts:
        raise ValueError("incomplete concurrent trials")
    return {"result": "conflict" if conflicts else "consistent", "conflicts": conflicts}


def verified(row):
    """Recompute the verdict before accepting saved reports for comparison."""
    if (
        not isinstance(row.get("scenario"), dict)
        or row.get("profile")
        != (SERVICE_PROFILE if "targets" in row["scenario"] else PROFILE)
        or not isinstance(row.get("issues"), dict)
        or row["issues"].keys() - {"races"}
        or row.keys()
        != {
            "profile",
            "scenario",
            "initial",
            "serial",
            "parallel",
            "result",
            "conflicts",
            "issues",
        }
    ):
        return False
    try:
        check = assess(
            row["scenario"], row["serial"], row["parallel"], partial=bool(row["issues"])
        )
    except ValueError:
        return False
    return row.get("initial") == row["serial"][0]["initial"] and all(
        observation_key(row.get(k)) == observation_key(v) for k, v in check.items()
    )


def service_view(row, layer):
    """Compare the controls and local outcome set, not scheduling noise."""
    controls = [
        {
            "state": trial["services"][layer],
            "calls": [event["services"][layer] for event in trial["events"]],
        }
        for trial in row["serial"]
    ]
    allowed = {observation_key(c["state"]["after"]) for c in controls}
    return {
        "serial": controls,
        "conflict": any(
            observation_key(t["services"][layer]["after"]) not in allowed
            for t in row["parallel"]
        ),
    }
