"""Independent acceptance checks for labeled requests and standalone batches."""

from . import batches, contract_ids, snapshots
from .contract_result import aggregate
from .model import require
from .observation_json import observation_key
from .sql import analyze


def valid_request(value):
    return (
        isinstance(value, dict)
        and isinstance(value.get("method"), str)
        and bool(value["method"].strip())
        and isinstance(value.get("path"), str)
        and value["path"].startswith("/")
        and not value["path"].startswith("//")
    )


def _jobs(value):
    if not isinstance(value, list):
        return False
    for index, item in enumerate(value):
        if not isinstance(item, dict) or item.keys() != {"kind", "args", "parent"}:
            return False
        parent = item["parent"]
        if not batches.descriptor({"kind": item["kind"], "args": item["args"]}) or (
            parent is not None and not (type(parent) is int and 0 <= parent < index)
        ):
            return False
    return True


def valid_state(value):
    if not isinstance(value, dict):
        return False
    try:
        batches._net_state([{"state": value}])
    except (ValueError, TypeError):
        return False
    return all(
        isinstance(table, str)
        and table
        and all(
            isinstance(key, str)
            and key
            and all(row is None or bool(row) for row in change.values())
            for key, change in rows.items()
        )
        for table, rows in value.items()
    )


_FIELDS = {
    "request": valid_request,
    "batch": batches.descriptor,
    "status": lambda value: type(value) is int and 100 <= value < 600,
    "body": lambda value: True,  # Any JSON value, including null.
    "headers": lambda value: snapshots.normalized_headers(value) is not None,
    "state": valid_state,
    "jobs": _jobs,
    "publish_after_commit": lambda value: isinstance(value, str) and value.strip(),
    "no_writes": lambda value: value is True,
}


def validate(contracts):
    require(isinstance(contracts, dict) and contracts, "expected case contracts")
    prepared = {}
    for name, spec in contracts.items():
        require(
            isinstance(name, str)
            and name.strip()
            and isinstance(spec, dict)
            and spec
            and spec.keys() <= _FIELDS.keys() | {"same_ids"},
            "expected named contracts with supported checks",
        )
        prepared[name] = spec.copy()
        for field, value in spec.items():
            if field == "same_ids":
                prepared[name][field] = contract_ids.compile_groups(
                    name, value, contracts
                )
            else:
                require(
                    _FIELDS[field](value), f"invalid {field} contract for case {name}"
                )
        if "batch" in spec:
            require(
                not spec.keys() & {"request", "status", "body", "headers"}
                and spec.get("publish_after_commit") != "@request",
                f"unexpected request checks in batch {name}",
            )
        if "no_writes" in spec:
            require(
                not spec.get("state") and "publish_after_commit" not in spec,
                f"conflicting write expectations for case {name}",
            )

    return prepared


def _writes(mysql):
    rows = [{"sql": sql, "args": []} for sql in mysql["statements"]]
    result = analyze(rows)
    if observation_key(result) != observation_key(mysql):
        raise ValueError("inconsistent SQL effects")
    return [
        i
        for i, item in enumerate(result["effects"])
        if item["kind"] in ("insert", "update", "delete")
    ]


def _no_writes(record, valid):
    # A rollback or a compensating write can leave the final state unchanged.
    paths = []
    missing = sorted({"state", "jobs", "mysql", "order"} - valid)
    if "state" in valid and record["state"]:
        paths.append("/state")
    streams = []
    if "jobs" in valid:
        jobs = record["jobs"]
        if jobs["foreground"]:
            paths.append("/jobs/foreground")
        for i, job in enumerate(jobs["events"]):
            root = f"/jobs/events/{i}"
            if job["state"]:
                paths.append(root + "/state")
            if job["attempts"] != 1 or job["status"] != "completed":
                missing.append(root)
            streams.append((root + "/mysql/effects", job["mysql"]))
    if {"mysql", "order"} <= valid and record["profile"] != batches.PROFILE:
        streams.append(
            ("/order/events", {**record["mysql"], "effects": record["order"]["events"]})
        )
    for location, sql in streams:
        try:
            paths.extend(f"{location}/{i}" for i in _writes(sql))
        except (ValueError, TypeError, RecursionError):
            missing.append(location)
    return {
        "result": "violation" if paths else "unknown" if missing else "match",
        "paths": paths,
        "missing": missing,
    }


def inspect(captures, case, spec, changes, publication):
    """Evaluate checks independently so one gap cannot hide a known violation."""
    if spec is None:
        return {"result": "unknown", "reason": "missing case contract"}
    record, valid = captures[case]
    fields = {}
    actual = {}
    if "request" in valid:
        actual["request"] = record["request"]
    if "batch" in valid:
        actual["batch"] = record["batch"]
    if "http" in valid:
        actual.update(status=record["http"]["status"], body=record["http"]["body"])
        if "headers" in spec:
            headers = snapshots.normalized_headers(record["http"].get("headers"))
            if headers is not None:
                actual["headers"] = headers
    elif (
        "request" in valid and "status" in spec and isinstance(record.get("http"), dict)
    ):
        # Even if an application failed before a complete response, a
        # concrete status mismatch remains a counterexample.
        status = record["http"].get("status")
        if type(status) is int and 100 <= status < 600 and status != spec["status"]:
            actual["status"] = status
    if "state" in valid and (
        record.get("profile") != snapshots.PROFILE
        or snapshots.covers(snapshots.scope(record), spec.get("state", {}))
    ):
        actual["state"] = record["state"]
    else:
        valid = valid - {"state"}
    if "jobs" in valid:
        actual["jobs"] = [
            {k: job[k] for k in ("kind", "args", "parent")}
            for job in record["jobs"]["events"]
        ]
    for field, expected in spec.items():
        if field == "same_ids":
            fields[field] = contract_ids.check(expected, captures)
        elif field == "publish_after_commit" and valid:
            fields[field] = publication(record, expected)
        elif field == "no_writes" and valid:
            fields[field] = _no_writes(record, valid)
        elif field in actual:
            if field == "headers":
                expected = snapshots.normalized_headers(expected)
            paths = list(changes(expected, actual[field], "/" + field))
            if field == "jobs":
                paths.extend(
                    f"/jobs/{i}/status"
                    for i, job in enumerate(record["jobs"]["events"])
                    if job["status"] != "completed"
                )
            fields[field] = {
                "result": "violation" if paths else "match",
                "paths": paths,
            }
        else:
            fields[field] = {
                "result": "unknown",
                "reason": "missing or inconsistent evidence",
            }
    return {
        "result": aggregate([entry["result"] for entry in fields.values()]),
        "checks": fields,
    }
