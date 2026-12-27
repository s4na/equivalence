"""Coordinate request and batch captures over isolated fixtures and services."""

import os
import shlex
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from secrets import token_hex

from . import batches
from .checkpoints import markers
from .driver import driver
from .fixtures import explore, plan_trials
from .jobs import drain
from .model import require
from .runtime import read_json
from .samples import Sample, observe, stable_record, with_sources
from .services import service_capture
from .state import MySQLSnapshot, delta, fingerprint, mysql_reader

# Keep the capture API available from its original module.
__all__ = [
    "MySQLSnapshot",
    "Sample",
    "driver",
    "fingerprint",
    "mysql_reader",
    "observe",
    "read_json",
    "record_cases",
    "with_sources",
]


def _invoke(app, request, capture, seen):
    """Service relays collect actual commands without application annotations."""
    capture.begin()
    try:
        raw = app(request)
    finally:
        trace = capture.end(allow_idle=True)
    require(isinstance(raw, dict), "expected a driver object")
    issues = raw.setdefault("issues", {})
    require(isinstance(issues, dict), "invalid driver issues")
    issues.update(trace.pop("issues"))
    if "timeline" in raw:
        issues["timeline"] = "timeline must come from the recorder"
        raw.pop("timeline")
    if "timeline" in trace:
        # The recorder owns the sequence. An absent marker must never look
        # like an execution that simply used fewer SQL statements.
        order = trace.pop("timeline")
        sql = raw.get("sql")
        if (
            not isinstance(sql, list)
            or len(sql) != order["events"].count("mysql")
            or issues.keys() & {"mysql", "redis", "search", "order"}
        ):
            issues["timeline"] = "incomplete cross-service order"
        raw["timeline"] = order
    for layer, log in trace.items():
        if log["calls"]:
            seen.add(layer)
        if layer in raw:
            log["driver"] = raw[layer]
        raw[layer] = log
    return raw


@dataclass
class _Target:
    app: object
    snapshot: MySQLSnapshot
    capture: object
    worker: object
    max_jobs: int

    def batch(self, spec):
        initial = self.snapshot()
        root = {"id": token_hex(16), **deepcopy(spec)}
        seen = set()
        issues = {}
        row = {
            "batch": spec,
            "profile": batches.PROFILE,
            "initial": fingerprint(initial),
            "issues": issues,
        }

        def execute(message):
            # The root goes to the driver. Descendants may use a separate
            # worker, but all executions share the recorder's service relays.
            app = (
                self.app
                if message["job"]["id"] == root["id"]
                else self.worker or self.app
            )
            reply = _invoke(app, message, self.capture, seen)
            for layer in ("redis", "search"):
                if layer in reply and layer not in self.capture.layers:
                    raise ValueError("batch service calls require a recorder relay")
            return reply

        try:
            bindings, rails = {}, {}
            jobs, after = drain(
                [root],
                execute,
                self.snapshot,
                initial,
                initial,
                self.max_jobs,
                bindings=bindings,
                rails=rails,
            )
            row.update(batches.summaries(jobs["events"]))
            row.update(jobs=jobs, state=delta(initial, after))
            if rails:
                row["rails"] = rails
            if bindings:
                row["bindings"] = {"jobs": bindings}
        except (ValueError, TypeError) as exc:
            issues["jobs"] = str(exc)
            issues["state"] = "incomplete batch execution"
        for layer in self.capture.layers:
            if layer not in seen:
                issues[layer] = "no service calls observed"
        return row

    def measure(self, spec):
        seen = set()
        sample = observe(
            spec, lambda req: _invoke(self.app, req, self.capture, seen), self.snapshot
        )
        issues = sample.raw["issues"]
        if self.worker is not None:
            try:
                sample.jobs, sample.after = drain(
                    sample.raw.get("jobs"),
                    lambda msg: _invoke(self.worker, msg, self.capture, seen),
                    self.snapshot,
                    sample.before,
                    sample.after,
                    self.max_jobs,
                    bindings=sample.job_bindings,
                    rails=sample.rails,
                )
                sample.jobs.update(markers(sample.raw))
            except ValueError as exc:
                issues["jobs"] = str(exc)
                issues["state"] = "missing final worker state"
        for layer in self.capture.layers:
            if layer not in seen:
                issues.setdefault(layer, "no service calls observed")
        return sample


def _observe_delivery(sink, *, drain_jobs):
    """Seal on the final reply, before taking snapshots or waiting for exit."""
    pending = 1

    def observe(send, message):
        nonlocal pending
        reply = send(message)
        if not isinstance(reply, dict):
            sink.gap("invalid operation reply")
            return reply
        acknowledgement = reply.pop("delivery", None)
        if (
            not isinstance(acknowledgement, dict)
            or acknowledgement.keys() != {"token", "completed"}
            or acknowledgement.get("completed") is not True
            or acknowledgement.get("token") != sink.env["EQUIV_DELIVERY_TOKEN"]
        ):
            sink.gap("missing operation acknowledgement")
        children = reply.get("jobs", [])
        if not isinstance(children, list) or (children and not drain_jobs):
            sink.gap("unobserved child work")
        elif drain_jobs:
            pending += len(children)
        pending -= 1
        if pending == 0:
            sink.seal(acknowledgement)
        return reply

    return observe


def record_cases(
    cases,
    command,
    database,
    variants=(),
    *,
    redis_port=None,
    search_port=None,
    timeline=False,
    worker=None,
    max_jobs=64,
    job_timeout=90,
    clone=None,
    columns=(),
    max_trials=16,
    required_paths=(),
    standalone=False,
    deliveries=None,
):
    """Run trusted local drivers serially against isolated synthetic fixtures."""
    require(isinstance(cases, dict) and cases, "expected named cases")
    if standalone:
        require(
            not (variants or clone or columns or required_paths),
            "source trials require HTTP requests",
        )
        require(
            all(
                isinstance(name, str) and name.strip() and batches.descriptor(spec)
                for name, spec in cases.items()
            ),
            "expected named batches with kind and args",
        )
    require(not (clone and variants), "choose variants or a disposable clone")
    require(bool(clone) == bool(columns), "use --explore and --column together")
    require(
        not required_paths or clone or variants, "source expectations require trials"
    )
    require(
        all(isinstance(p, str) and p.startswith("/") for p in required_paths),
        "expected HTTP JSON pointers",
    )
    require(1 <= max_jobs <= 1024 and 1 <= job_timeout <= 3600, "invalid worker limits")
    for spec in () if standalone else cases.values():
        if (
            not isinstance(spec, dict)
            or not isinstance(spec.get("method"), str)
            or not spec["method"]
            or not isinstance(spec.get("path"), str)
            or not spec["path"].startswith("/")
            or spec["path"].startswith("//")
            or ((variants or clone) and spec["method"] != "GET")
        ):
            raise ValueError("expected local paths and GET-only source trials")
    pairs = [(command, database), *variants]
    if clone:
        pairs.append(clone)
    commands = [(shlex.split(app), shlex.split(db)) for app, db in pairs]
    if any(not app or not db for app, db in commands) or (
        worker is not None and not shlex.split(worker)
    ):
        raise ValueError("expected driver and MySQL commands")

    def ports(value):
        if value is None:
            return [None] * len(commands)
        values = value if isinstance(value, (tuple, list)) else [value]
        require(
            all(type(p) is int and 0 < p < 65536 for p in values)
            and len(values) == len(set(values)) == len(commands),
            "provide a distinct loopback port per fixture for each recorded service",
        )
        return values

    redis, search = ports(redis_port), ports(search_port)
    require(not (set(redis) & set(search) - {None}), "service ports overlap")
    require(not timeline or redis_port or search_port, "timeline needs a service port")
    if deliveries is not None:
        from .delivery import validate

        require(
            isinstance(deliveries, dict) and deliveries.keys() == cases.keys(),
            "provide delivery expectations for every case",
        )
        require(not variants and not clone, "delivery checks need isolated cases")
        for expected in deliveries.values():
            validate(expected)
    readers = [mysql_reader(db) for _, db in commands]
    if clone:
        plan_trials(
            readers[0](), readers[1], columns, max_trials, baseline_reader=readers[0]
        )
    with ExitStack() as stack:

        def launch(app, reader, r, s, *, scope=stack, sink=None):
            capture = scope.enter_context(service_capture(r, s, timeline=timeline))
            env = os.environ.copy()
            for key in (
                "EQUIV_REDIS_URL",
                "EQUIV_SEARCH_URL",
                "EQUIV_SQL_EVENTS",
                "EQUIV_HTTP_URL",
                "EQUIV_SMTP_HOST",
                "EQUIV_SMTP_PORT",
                "EQUIV_DELIVERY_TOKEN",
            ):
                env.pop(key, None)
            env.update(capture.env)
            if sink is not None:
                env.update(sink.env)
            run = scope.enter_context(
                driver(app, env=env, timeout=job_timeout if standalone else 90)
            )
            work = None
            if worker is not None:
                cmd = app if worker == "-" else shlex.split(worker)
                work = scope.enter_context(driver(cmd, env=env, timeout=job_timeout))
            if sink is not None:
                # Share the pending count across the foreground and the worker.
                observed = _observe_delivery(sink, drain_jobs=standalone or bool(work))
                run = partial(observed, run)
                if work:
                    work = partial(observed, work)
            return _Target(run, reader, capture, work, max_jobs)

        if deliveries is not None:
            from .delivery import receiver

            result = {}
            for name, spec in cases.items():
                # Give each case its own token and keep the receiver alive
                # until both the driver and any worker have exited.
                with receiver(deliveries[name]) as sink, ExitStack() as scope:
                    target = launch(
                        commands[0][0],
                        readers[0],
                        redis[0],
                        search[0],
                        scope=scope,
                        sink=sink,
                    )
                    row = (
                        target.batch(spec)
                        if standalone
                        else target.measure(spec).record()
                    )
                row["delivery"] = sink.report()
                result[name] = row
            return result

        primary, *others = [
            launch(app, reader, r, s)
            for (app, _), reader, r, s in zip(
                commands, readers, redis, search, strict=True
            )
        ]
        result = {}
        for name, spec in cases.items():
            if standalone:
                result[name] = primary.batch(spec)
                continue
            sample = primary.measure(spec)
            if not others:
                result[name] = sample.record()
                continue
            repeat = primary.measure(spec)
            if clone:
                target = others[0]
                # Verify the unchanged control before varying a single cell.
                try:
                    stable_record(sample, repeat, None)
                    stable_record(sample, target.measure(spec), None)
                except ValueError as exc:
                    row = with_sources(sample, repeat, [])
                    row["issues"]["sources"] = str(exc)
                    result[name] = row
                    continue
                trials = explore(
                    sample.before,
                    target.snapshot,
                    columns,
                    max_trials,
                    partial(target.measure, spec),
                    baseline_reader=primary.snapshot,
                )
            else:
                trials = [(t.measure(spec), t.measure(spec)) for t in others]
            result[name] = with_sources(
                sample, repeat, trials, required_paths=required_paths
            )
        return result
