"""Exercise a committed prefix, process restart and duplicate delivery on real fixtures."""

import json
import os
import shlex
import subprocess
from collections import Counter
from secrets import token_hex

from .batches import descriptor
from .flows import changes
from .jobs import drain
from .model import Unsupported, require
from .rails_evidence import gaps as rails_gaps
from .recording import driver, fingerprint, mysql_reader
from .runtime import observation_key
from .state import delta


def once(expected, interrupted, resumed, replayed):
    """Count durable work, independent of page sizes and traversal order."""
    return bool(
        expected
        and len(set(expected)) == len(expected)
        and Counter(interrupted + resumed) == Counter(expected)
        and not replayed
    )


def _key(value):
    return type(value) is int or isinstance(value, str) and bool(value)


def _index(key):
    return json.dumps([key], separators=(",", ":"))


def _validate(spec):
    require(
        isinstance(spec, dict)
        and spec.keys() == {"batch", "table", "keys", "set", "stop_after"}
        and descriptor(spec["batch"])
        and isinstance(spec["table"], str)
        and spec["table"]
        and isinstance(spec["set"], dict)
        and spec["set"]
        and isinstance(spec["keys"], list)
        and all(_key(key) for key in spec["keys"])
        and len(set(spec["keys"])) == len(spec["keys"]) <= 10_000
        and type(spec["stop_after"]) is int
        and 0 < spec["stop_after"] < len(spec["keys"]),
        "expected batch, table, distinct keys, final column values and an interior stop_after",
    )


def _satisfied(row, fields):
    return isinstance(row, dict) and all(
        key in row and observation_key(row[key]) == observation_key(value)
        for key, value in fields.items()
    )


def _pending(spec, snapshot):
    table = snapshot.get(spec["table"], {})
    for key in spec["keys"]:
        row = table.get(_index(key))
        if (
            not row
            or not spec["set"].keys() <= row.keys()
            or _satisfied(row, spec["set"])
        ):
            return False
    return True


def _ids(result):
    pages = result.get("pages") if isinstance(result, dict) else None
    if not (
        isinstance(pages, list)
        and all(
            isinstance(page, list) and page and all(_key(key) for key in page)
            for page in pages
        )
        and sum(map(len, pages)) <= 10_000
    ):
        raise ValueError("missing committed pages")
    return [key for page in pages for key in page]


def _phase(spec, kind, launch, reader, before, identity):
    root = {"id": identity, **spec["batch"]}
    with launch() as send:

        def work(message):
            if kind == "interrupt" and message["job"]["id"] == identity:
                message = {**message, "stop_after": spec["stop_after"]}
            return send(message)

        traces = {}
        jobs, after = drain([root], work, reader, before, before, 64, rails=traces)
    if traces and rails_gaps({"jobs": jobs, "rails": traces}):
        raise ValueError("unverified Rails dispatch or effects")
    if fingerprint(reader()) != fingerprint(after):
        raise ValueError("state changed after driver reply")
    events = jobs["events"]
    if any(
        event["attempts"] != 1 or "redis" in event or "search" in event
        for event in events
    ):
        raise ValueError("unexpected internal retries or service effects")
    first = events[0]
    if kind == "interrupt" and first["status"] != "failed":
        raise ValueError("interruption not observed")
    ids = _ids(first.get("result"))
    state = delta(before, after)
    errors = []
    if any(
        event["status"] != "completed" for event in events[int(kind == "interrupt") :]
    ):
        errors.append("failed job")
    if kind == "interrupt" and len(ids) != spec["stop_after"]:
        errors.append("wrong interruption point")
    if kind == "replay" and (state or len(events) != 1):
        errors.append("duplicate delivery changed state or published work")
    rows = first["state"].get(spec["table"], {})
    if any(spec["table"] in event["state"] for event in events[1:]):
        errors.append("child changed the root work table")
    if rows.keys() != {_index(key) for key in ids} or any(
        not _satisfied(change["after"], spec["set"]) for change in rows.values()
    ):
        errors.append("committed pages disagree with independent row changes")
    return {
        "ids": ids,
        "jobs": events,
        **({"rails": traces} if traces else {}),
        "state": state,
        "errors": errors,
    }, after


def _exercise(spec, launch, reader, start):
    current = start
    runs = {}
    identity = token_hex(16)
    errors = []
    for kind in ("interrupt", "resume", "replay"):
        try:
            if fingerprint(reader()) != fingerprint(current):
                raise ValueError("fixture changed between deliveries")
            run, current = _phase(spec, kind, launch, reader, current, identity)
        except (OSError, ValueError, subprocess.SubprocessError, Unsupported) as exc:
            # Retain observations made before a timeout or incomplete reply.
            reason = (
                str(exc)
                if isinstance(exc, (ValueError, Unsupported))
                else "driver or database failure"
            )
            return {"runs": runs, "errors": errors, "gap": f"{kind}: {reason}"}
        runs[kind] = run
        errors.extend(f"{kind}: {error}" for error in run["errors"])
    ids = [run["ids"] for run in runs.values()]
    if not once(spec["keys"], *ids):
        errors.append("missing, unexpected or repeated work")
    if any(
        not _satisfied(current[spec["table"]].get(_index(key)), spec["set"])
        for key in spec["keys"]
    ):
        errors.append("missing final values")
    return {"runs": runs, "state": delta(start, current), "errors": errors}


def _effects(side):
    # Page boundaries, callback names and SQL spelling are diagnostic only.
    result = {}
    for phase, run in side["runs"].items():
        result[phase] = {
            "state": run["state"],
            "children": [
                {
                    k: event[k]
                    for k in ("parent", "kind", "args", "status", "state", "result")
                    if k in event
                }
                for event in run["jobs"][1:]
            ],
            "result": {
                k: v for k, v in run["jobs"][0]["result"].items() if k != "pages"
            },
        }
    return result


def compare_recovery(spec, left, right):
    """Each side provides a fresh driver context per delivery and an independent reader."""
    _validate(spec)
    report = {"spec": spec, "result": "unknown"}
    a, b = left[1](), right[1]()
    if fingerprint(a) != fingerprint(b) or not _pending(spec, a):
        return {**report, "reason": "different initial data or missing pending keys"}
    report["initial"] = fingerprint(a)
    gaps = []
    for name, target, start in (("left", left, a), ("right", right, b)):
        report[name] = _exercise(spec, *target, start)
        if "gap" in report[name]:
            gaps.append(f"{name}: " + report[name]["gap"])
    if gaps:
        report["gaps"] = gaps
    a, b = _effects(report["left"]), _effects(report["right"])
    report["paths"] = [
        path
        for phase in sorted(a.keys() & b.keys())
        for path in changes(a[phase], b[phase], f"/{phase}")
    ]
    if not gaps:
        report["result"] = "match"
    if report.get("paths") or any(
        report.get(side, {}).get("errors") for side in ("left", "right")
    ):
        report["result"] = "different"
    return report


def run_recovery(spec, left, right):
    _validate(spec)
    require(shlex.split(left[1]) != shlex.split(right[1]), "use two isolated databases")
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"EQUIV_SQL_EVENTS", "EQUIV_REDIS_URL", "EQUIV_SEARCH_URL"}
    }

    def target(command, database):
        app, cli = shlex.split(command), shlex.split(database)
        require(app and cli, "expected driver and database commands")
        return lambda: driver(app, env=env), mysql_reader(cli)

    return compare_recovery(spec, target(*left), target(*right))
