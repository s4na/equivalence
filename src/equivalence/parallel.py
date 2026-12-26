"""Run independent local job drivers against one disposable MySQL fixture."""

import os
import shlex
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from secrets import token_hex

from . import races
from .model import Unsupported, require
from .recording import driver, fingerprint, mysql_reader
from .sql import analyze
from .state import delta


def _completion(reply, identity, stops):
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
    if not sql["statements"]:
        raise ValueError("empty job SQL trace")
    return {
        "status": reply["status"],
        "result": reply["result"],
        "attempts": reply.get("attempts", 1),
        "checkpoints": stops,
        "mysql": sql,
    }


def _group(jobs, stops, launch):
    """No process gets a resume message until all have reached the named stop."""
    ids = [{"token": token_hex(16), "id": token_hex(16)} for _ in jobs]
    messages = [
        {"token": identity["token"], "job": {"id": identity["id"], **job}}
        for identity, job in zip(ids, jobs, strict=True)
    ]
    with ExitStack() as stack:
        drivers = [stack.enter_context(launch()) for _ in jobs]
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
            _completion(reply, identity, stops)
            for reply, identity in zip(
                pool.map(dispatch, drivers, messages), ids, strict=True
            )
        ]


def execute(scenario, snapshot, reset, launch):
    """Keep trial state global, never assign a concurrent write to one job."""
    jobs, stops = scenario["jobs"], scenario["checkpoints"]
    serial, parallel = [], []
    row = {
        "profile": races.PROFILE,
        "scenario": scenario,
        "serial": serial,
        "parallel": parallel,
        "issues": {},
    }

    def trial(order=None):
        reset()
        before = snapshot()
        initial = fingerprint(before)
        if row.setdefault("initial", initial) != initial:
            raise ValueError("reset did not reproduce the starting data")
        record = {"initial": initial}
        if order is None:
            events = _group(jobs, stops, launch)
        else:
            record["order"] = order
            events = [None] * len(jobs)
            for i in order:
                (events[i],) = _group([jobs[i]], stops, launch)
        record["events"] = events
        record["state"] = delta(before, snapshot())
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
        if "initial" in row and fingerprint(snapshot()) != row["initial"]:
            raise ValueError("failed to restore the race fixture")
    return row


def run_cases(cases, command, database, restore, *, timeout=90):
    """All commands, including the reset, come from explicit CLI options."""
    require(
        isinstance(cases, dict)
        and cases
        and all(
            isinstance(k, str) and k.strip() and races.valid_scenario(spec)
            for k, spec in cases.items()
        ),
        "expected named scenarios with two or three jobs and shared checkpoints",
    )
    require(type(timeout) is int and 1 <= timeout <= 3600, "invalid job timeout")
    app, db, reset_command = map(shlex.split, (command, database, restore))
    require(
        app and db and reset_command, "expected driver, database and reset commands"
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

    def launch():
        return driver(app, env=env, timeout=timeout)

    snapshot = mysql_reader(db)
    return {
        name: execute(scenario, snapshot, reset, launch)
        for name, scenario in cases.items()
    }
