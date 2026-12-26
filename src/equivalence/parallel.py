"""Run independent local job drivers against disposable service fixtures."""

import os
import shlex
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from secrets import token_hex

from . import races, service_state
from .model import Unsupported, require
from .recording import driver, fingerprint, mysql_reader
from .services import service_capture
from .sql import analyze
from .state import delta


def _completion(reply, identity, stops, *, services=False):
    if not (
        isinstance(reply, dict)
        and identity.items() <= reply.items()
        and reply.get("jobs") == []
        and reply.get("issues", {}) == {}
        and "result" in reply
        and reply.get("status") in ("completed", "failed")
        and type(reply.get("attempts", 1)) is int
        and reply.get("attempts", 1) > 0
        and not reply.keys() & {"checkpoint", "redis", "search", "timeline"}
    ):
        raise ValueError("incomplete job completion or unsupported effects")
    sql = analyze(reply.get("sql"))
    if not services and not sql["statements"]:
        raise ValueError("empty job SQL trace")
    return {
        "status": reply["status"],
        "result": reply["result"],
        "attempts": reply.get("attempts", 1),
        "checkpoints": stops,
        "mysql": sql,
    }


def _group(jobs, stops, launch, ports, targets):
    # A relay belongs to exactly one process. Keep it alive through driver
    # shutdown so an unfinished operation cannot cross a trial boundary.
    with ExitStack() as stack:
        captures = []
        if targets:
            for _ in jobs:
                capture = stack.enter_context(
                    service_capture(
                        ports.get("redis"), ports.get("search"), targets=targets
                    )
                )
                capture.begin()
                captures.append(capture)
        events = _dispatch(jobs, stops, launch, captures)
        for index, capture in enumerate(captures):
            trace = capture.end(allow_idle=True)
            if trace.pop("issues"):
                raise ValueError("incomplete concurrent service trace")
            events[index]["services"] = {
                layer: log["calls"] for layer, log in trace.items()
            }
        return events


def _dispatch(jobs, stops, launch, captures):
    """No process gets a resume message until all have reached the named stop."""
    ids = [{"token": token_hex(16), "id": token_hex(16)} for _ in jobs]
    messages = [
        {"token": identity["token"], "job": {"id": identity["id"], **job}}
        for identity, job in zip(ids, jobs, strict=True)
    ]
    with ExitStack() as stack:
        drivers = [
            stack.enter_context(launch(captures[i].env) if captures else launch())
            for i in range(len(jobs))
        ]
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(jobs)))

        def dispatch(run, message):
            return run(message)

        for stop in stops:
            replies = list(pool.map(dispatch, drivers, messages))
            if replies != [{**identity, "checkpoint": stop} for identity in ids]:
                raise ValueError("missing or mismatched checkpoint")
            # An early completion queued before the barrier was released
            # must not be mistaken for a response to the resume message.
            ids = [{"token": token_hex(16), "id": identity["id"]} for identity in ids]
            messages = [{**identity, "resume": stop} for identity in ids]
        return [
            _completion(reply, identity, stops, services=bool(captures))
            for reply, identity in zip(
                pool.map(dispatch, drivers, messages), ids, strict=True
            )
        ]


def execute(scenario, snapshot, reset, launch, *, ports=None):
    """Keep trial state global, never assign a concurrent write to one job."""
    jobs, stops = scenario["jobs"], scenario["checkpoints"]
    targets = scenario.get("targets")
    serial, parallel = [], []
    originals = {}
    row = {
        "profile": races.SERVICE_PROFILE if targets else races.PROFILE,
        "scenario": scenario,
        "serial": serial,
        "parallel": parallel,
        "issues": {},
    }

    def read():
        rows = snapshot() if snapshot else None
        stores = service_state.snapshot(ports, targets) if targets else {}
        initial = fingerprint([rows, stores] if targets else rows)
        return rows, stores, initial

    def trial(order=None):
        reset()
        before, start, initial = read()
        if row.setdefault("initial", initial) != initial:
            raise ValueError("reset did not reproduce the starting data")
        record = {"initial": initial}
        if order is None:
            events = _group(jobs, stops, launch, ports, targets)
        else:
            record["order"] = order
            events = [None] * len(jobs)
            for i in order:
                (events[i],) = _group([jobs[i]], stops, launch, ports, targets)
        record["events"] = events
        after, finish, _ = read()
        record["state"] = delta(before, after) if snapshot else {}
        if targets:
            record["services"] = {
                layer: {"before": start[layer], "after": finish[layer]}
                for layer in targets
            }
        # Preserve a witnessed conflict if a later trace is incomplete.
        races.check_trial(record, scenario, initial, order, originals)
        return record

    try:
        for order in races.controls(scenario):
            serial.append(trial(order))
        for _ in range(scenario.get("trials", 2)):
            parallel.append(trial())
        row.update(races.assess(scenario, serial, parallel))
    except (ValueError, Unsupported, OSError, subprocess.SubprocessError) as exc:
        # Never echo the user's database or reset command in a capture.
        reason = (
            str(exc)
            if isinstance(exc, ValueError)
            else "trial command failed or timed out"
        )
        row.update(result="unknown", issues={"races": reason})
        # A later timeout cannot erase an already witnessed conflict.
        with suppress(ValueError):
            row.update(races.assess(scenario, serial, parallel, partial=True))
    finally:
        reset()
        if "initial" in row and read()[2] != row["initial"]:
            raise ValueError("failed to restore the race fixture")
    return row


def run_cases(
    cases,
    command,
    database,
    restore,
    *,
    timeout=90,
    redis_port=None,
    search_port=None,
    redis_keys=(),
    search_docs=(),
):
    """All commands, including the reset, come from explicit CLI options."""
    require(
        isinstance(cases, dict)
        and cases
        and all(
            isinstance(k, str)
            and k.strip()
            and races.valid_scenario(spec)
            and "targets" not in spec
            for k, spec in cases.items()
        ),
        "expected named scenarios with two or three jobs and shared checkpoints",
    )
    require(type(timeout) is int and 1 <= timeout <= 3600, "invalid job timeout")
    ports, targets = {}, {}
    for layer, port, names in (
        ("redis", redis_port, redis_keys),
        ("search", search_port, search_docs),
    ):
        if port is None and not names:
            continue
        require(
            type(port) is int and 1 <= port <= 65535 and port not in ports.values(),
            "expected distinct loopback ports for concurrent services",
        )
        ports[layer] = port
        targets[layer] = sorted(names)
    require(
        not targets or service_state.valid_targets(targets),
        "expected explicit Redis keys or index/id documents",
    )
    app, db, reset_command = map(shlex.split, (command, database or "", restore))
    require(
        app and (db if database is not None else targets) and reset_command,
        "expected driver, at least one store and a reset command",
    )
    env = os.environ.copy()
    for key in ("EQUIV_REDIS_URL", "EQUIV_SEARCH_URL", "EQUIV_SQL_EVENTS"):
        env.pop(key, None)

    def reset():
        subprocess.run(
            reset_command,
            check=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )

    def launch(relays=None):
        return driver(app, env={**env, **(relays or {})}, timeout=timeout)

    snapshot = mysql_reader(db) if db else None
    if targets:
        cases = {
            k: {**v, "targets": targets, "mysql": bool(db)} for k, v in cases.items()
        }
    return {
        name: execute(scenario, snapshot, reset, launch, ports=ports)
        for name, scenario in cases.items()
    }
