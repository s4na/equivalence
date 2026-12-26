"""Request-local MySQL evidence. No route, table or response field conventions."""

import hashlib
import json
import os
import shlex
import subprocess
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from functools import partial
from queue import Empty, Queue
from secrets import token_hex
from threading import Thread
from time import monotonic

from . import batches
from .bindings import statement_bindings
from .checkpoints import markers
from .fixtures import explore, plan_trials
from .flows import ALL_LAYERS, call_labels, changes
from .jobs import drain
from .model import require
from .runtime import observation_key, read_json
from .services import service_capture
from .sql import analyze
from .state import MySQLSnapshot, delta, source_changes


def fingerprint(snapshot):
    data = json.dumps(snapshot, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


@dataclass
class Sample:
    request: dict
    raw: dict
    before: dict
    after: dict
    jobs: dict | None = None
    job_bindings: dict = field(default_factory=dict)
    rails: dict = field(default_factory=dict)

    def record(self, adapter=None):
        """Keep the DB observations independent of any application projection."""
        if adapter is None:
            record = {"request": self.request, "http": self.raw["http"], "issues": {}}
            for key in ("params", "redis", "search", "assembly", "links"):
                if key in self.raw:
                    record[key] = self.raw[key]
        else:
            # Projections may consume or rewrite their inputs. Preserve the
            # original calls for the recorder's independent sequence.
            record = adapter(self.request, deepcopy(self.raw))
            record["projection"] = "adapter"
            record.pop("bindings", None)
            record.pop("timeline", None)
            record.pop("timeline_calls", None)
        traces = dict(self.rails)
        if "rails" in self.raw:
            traces["request"] = self.raw["rails"]
        if traces:
            record["rails"] = traces
        if "timeline" in self.raw:
            record["timeline"] = self.raw["timeline"]
        issues = record["issues"]
        reported = self.raw.get("issues", {})
        require(
            isinstance(reported, dict) and reported.keys() <= set(ALL_LAYERS),
            "invalid driver issues",
        )
        issues.update(reported)
        if self.jobs is not None:
            record["jobs"] = self.jobs
            if self.job_bindings:
                record["bindings"] = {"jobs": self.job_bindings}
        elif "jobs" in self.raw or self.raw.get("enqueues", []) != []:
            issues.setdefault("jobs", "job execution was not observed")
            issues.setdefault("state", "pending background effects")
        http = record["http"]
        if (
            type(http.get("status")) is not int
            or "body" not in http
            or not 100 <= http["status"] < 500
        ):
            issues["http"] = "incomplete or failed HTTP observation"
        record["profile"] = "mysql"
        record["initial"] = fingerprint(self.before)
        record["state"] = delta(self.before, self.after)
        try:
            sql = analyze(self.raw.get("sql"))
            if "mysql" not in issues and (rows := statement_bindings(self.raw["sql"])):
                record.setdefault("bindings", {})["request"] = rows
            record["order"] = {"events": sql["effects"]}
            if adapter is None:
                record["mysql"] = {"statements": sql["statements"]}
            elif "timeline" in record:
                record["timeline_calls"] = call_labels(sql, self.raw)
        except ValueError as exc:
            issues["order"] = str(exc)
            issues.setdefault("mysql", str(exc))
        if "timeline" in record and issues.keys() & {
            "mysql",
            "order",
            "redis",
            "search",
            "jobs",
        }:
            issues["timeline"] = "incomplete cross-service order"
        return record


def observe(request, dispatch, snapshot):
    """Run exactly one request between independent consistent reads."""
    before = snapshot()
    raw = dispatch(request)
    after = snapshot()
    require(
        isinstance(raw, dict) and isinstance(raw.get("http"), dict),
        "expected driver output with an HTTP response",
    )
    return Sample(request, raw, before, after)


def _stable(first, second, adapter, *, trial=False):
    rows = []
    for sample in (first, second):
        record = sample.record(adapter)
        if (
            (record["issues"] and not trial)
            or record["issues"].keys() & {"mysql", "order", "jobs", "state"}
            or sample.request.get("method") != "GET"
            or type(record["http"].get("status")) is not int
            or not 200 <= record["http"]["status"] < 600
            or record["state"]
            or record.get("jobs", {}).get("events")
            or any(
                event["kind"] in ("insert", "update", "delete")
                for event in record["order"]["events"]
            )
        ):
            raise ValueError("source trials require successful, read-only observations")
        record.pop("bindings", None)
        rows.append(record)
    if observation_key(rows[0]) != observation_key(rows[1]):
        raise ValueError("unstable request, fixture or observations")
    return rows[0]


def with_sources(baseline, repeat, trials, adapter=None, *, required_paths=()):
    """Retain every measured layer for each isolated, single-change fixture."""
    record = baseline.record(adapter)
    record.update(profile="mysql+sources", sources={}, fixtures=[])
    try:
        _stable(baseline, repeat, adapter)
    except ValueError as exc:
        record["issues"]["sources"] = str(exc)
        return record

    gaps = []
    observed = set()
    for index, (one, two) in enumerate(trials, 1):
        try:
            trial = _stable(one, two, adapter, trial=True)
            if observation_key(one.request) != observation_key(baseline.request):
                raise ValueError("source trial request changed")
            changed = delta(baseline.before, one.before)
            names = source_changes(baseline.before, one.before)
            if len(names) != 1 or sum(map(len, changed.values())) != 1:
                raise ValueError("vary exactly one cell or the existence of one row")
            label = fingerprint(one.before)
            if label in record["sources"]:
                raise ValueError("duplicate source trial")
            missing = (set(record) & set(ALL_LAYERS)) - trial.keys() - {"sources"}
            for layer in sorted(missing):
                trial["issues"][layer] = "missing trial observation"
            if trial["issues"]:
                gaps.append(
                    f"trial {index}: incomplete layers {sorted(trial['issues'])}"
                )
            influence = {
                layer: list(changes(record[layer], trial[layer]))
                for layer in ALL_LAYERS
                if layer in record and layer in trial and layer not in trial["issues"]
            }
            paths = influence.get("http", [])
            observed.update(paths)
            fields = {
                key: trial[key]
                for key in (*ALL_LAYERS, "timeline_calls")
                if key in trial and key != "sources"
            }
            record["sources"][label] = {
                "source": names[0],
                "row": next(iter(next(iter(changed.values())))),
                "paths": paths,
                "influence": {key: value for key, value in influence.items() if value},
                "issues": trial["issues"],
                **fields,
            }
        except ValueError as exc:
            gaps.append(f"trial {index}: {exc}")

    if not record["sources"]:
        gaps.append("no valid source trials")
    record["fixtures"] = sorted(record["sources"])
    for path in sorted(set(required_paths) - observed):
        gaps.append(f"no observed influence on {path}")
    if gaps:
        record["issues"]["sources"] = gaps
    return record


def mysql_reader(command):
    """Create an independent reader using an explicit MySQL CLI command."""

    def query(sql):
        result = subprocess.run(
            command,
            input=sql,
            text=True,
            stdout=subprocess.PIPE,
            check=True,
            timeout=30,
        )
        return [line.split("\t") for line in result.stdout.splitlines()]

    return MySQLSnapshot(query)


@contextmanager
def driver(command, *, env=None, timeout=90):
    """Run a trusted line-oriented test driver, never via a shell."""
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env
    ) as proc:
        replies = Queue()

        def read():
            try:
                for line in proc.stdout:
                    replies.put(line)
            finally:
                replies.put(None)

        reader = Thread(target=read, daemon=True)
        reader.start()

        def dispatch(request):
            payload = (json.dumps(request, allow_nan=False) + "\n").encode()
            deadline = monotonic() + timeout
            errors = []

            def write():
                try:
                    proc.stdin.write(payload)
                    proc.stdin.flush()
                except OSError as exc:
                    errors.append(exc)

            # A stalled worker can fill the pipe before it reads a large job.
            writer = Thread(target=write, daemon=True)
            writer.start()
            writer.join(timeout)
            if writer.is_alive():
                proc.kill()
                writer.join(timeout=5)
                raise TimeoutError("test driver did not read its input")
            if errors:
                raise errors[0]
            try:
                line = replies.get(timeout=max(0, deadline - monotonic()))
            except Empty:
                raise TimeoutError("test driver did not flush a reply") from None
            if line is None:
                raise ValueError("test driver exited before replying")
            return read_json(line)

        try:
            yield dispatch
            proc.stdin.close()
            code = proc.wait(timeout=15)
            reader.join(timeout=5)
            if code != 0 or reader.is_alive() or replies.get_nowait() is not None:
                raise ValueError("test driver failed or returned extra data")
        finally:
            if proc.poll() is None:
                proc.kill()
            reader.join(timeout=5)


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
                    _stable(sample, repeat, None)
                    _stable(sample, target.measure(spec), None)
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
