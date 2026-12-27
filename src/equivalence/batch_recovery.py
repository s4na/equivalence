"""Exercise a committed prefix, process restart and duplicate delivery on real fixtures."""

import json
import os
import shlex
import subprocess
from collections import Counter
from functools import partial
from secrets import token_hex

from .batch_crash import interrupt, valid_cut
from .batches import descriptor
from .driver import driver
from .flow_fields import changes
from .jobs import drain
from .model import Unsupported, require
from .rails_evidence import gaps as rails_gaps
from .runtime import observation_key
from .state import delta, fingerprint, mysql_reader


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
        and spec.keys() - {"crash"} == {"batch", "table", "keys", "set", "stop_after"}
        and type(spec.get("crash", False)) is bool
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


def _crash_phase(spec, crash, before, identity):
    if crash is None:
        raise ValueError("missing process driver for crash verification")
    reply, live, dirty, after = crash(
        {"id": identity, **spec["batch"]}, spec["stop_after"]
    )
    ids = _ids(reply)
    pending = reply["pending"]
    if not _key(pending):
        raise ValueError("missing pending transaction key")
    table = spec["table"]
    visible = delta(before, live).get(table, {})
    state = delta(before, after)
    survived = state.get(table, {})
    errors = []
    if not valid_cut(
        spec["keys"],
        spec["stop_after"],
        ids,
        pending,
        [json.loads(key)[0] for key in visible],
        [json.loads(key)[0] for key in survived],
    ) or any(
        not _satisfied(change["after"], spec["set"]) for change in survived.values()
    ):
        errors.append("wrong committed keys or values at crash")
    if delta(live, after):
        errors.append("committed state changed across driver death")
    # A driver parked outside a transaction cannot demonstrate rollback.
    writes = delta(live, dirty).get(table, {})
    if not errors and (
        writes.keys() != {_index(pending)}
        or not _satisfied(writes[_index(pending)]["after"], spec["set"])
    ):
        raise ValueError("pending write not independently observed")
    return {
        "ids": ids,
        "crash": {
            "signal": "SIGKILL",
            "pending": pending,
            "visible": visible,
            "writes": writes,
        },
        "state": state,
        "errors": errors,
    }, after


def _exercise(spec, start, launch, reader, crash=None):
    current = start
    runs = {}
    identity = token_hex(16)
    errors = []
    gap = None
    for kind in ("interrupt", "resume", "replay"):
        try:
            if fingerprint(reader()) != fingerprint(current):
                raise ValueError("fixture changed between deliveries")
            if kind == "interrupt" and spec.get("crash"):
                run, current = _crash_phase(spec, crash, current, identity)
            else:
                run, current = _phase(spec, kind, launch, reader, current, identity)
        except (OSError, ValueError, subprocess.SubprocessError, Unsupported) as exc:
            # Retain observations made before a timeout or incomplete reply.
            reason = (
                str(exc)
                if isinstance(exc, (ValueError, Unsupported))
                else "driver or database failure"
            )
            gap = f"{kind}: {reason}"
            break
        runs[kind] = run
        errors.extend(f"{kind}: {error}" for error in run["errors"])
    # A lost replay cannot repair missing or duplicated work at resumption.
    # With only the interrupt observed, completion is not yet required.
    prefix = runs.get("interrupt", {}).get("ids", [])
    if "resume" in runs:
        replayed = runs.get("replay", {}).get("ids", [])
        invalid = not once(spec["keys"], prefix, runs["resume"]["ids"], replayed)
    else:
        invalid = bool(Counter(prefix) - Counter(spec["keys"]))
    if invalid:
        errors.append("missing, unexpected or repeated work")
    if gap:
        return {"runs": runs, "errors": errors, "gap": gap}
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
        if "crash" in run:
            # The killed process never returned a completion or a child list.
            result[phase] = {"state": run["state"]}
            continue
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
        report[name] = _exercise(spec, start, *target)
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
        reader = mysql_reader(cli)
        return (
            partial(driver, app, env=env),
            reader,
            partial(interrupt, app, env, reader=reader),
        )

    return compare_recovery(spec, target(*left), target(*right))
