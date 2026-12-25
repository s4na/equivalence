"""Request-local MySQL evidence. No route, table or response field conventions."""

import hashlib
import json
import shlex
import subprocess
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from queue import Empty, Queue
from threading import Thread

from .flows import ALL_LAYERS, changes
from .model import require
from .runtime import load_observations, observation_key
from .sql import analyze
from .state import MySQLSnapshot, delta, source_changes


def read_json(data):
    # JSON serialization must preserve the input, including numeric precision.
    parsed = json.loads(data)
    require(
        observation_key(load_observations(data)) == observation_key(parsed),
        "inexact JSON number",
    )
    return parsed


def fingerprint(snapshot):
    data = json.dumps(snapshot, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


@dataclass
class Sample:
    request: dict
    raw: dict
    before: dict
    after: dict

    def record(self, adapter=None):
        """Keep the DB observations independent of any application projection."""
        if adapter is None:
            record = {"request": self.request, "http": self.raw["http"], "issues": {}}
            for key in ("params", "redis", "search", "assembly", "links"):
                if key in self.raw:
                    record[key] = self.raw[key]
        else:
            record = adapter(self.request, self.raw)
            record["projection"] = "adapter"
        issues = record["issues"]
        reported = self.raw.get("issues", {})
        require(
            isinstance(reported, dict) and reported.keys() <= set(ALL_LAYERS),
            "invalid driver issues",
        )
        issues.update(reported)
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
            record["order"] = {"events": sql["effects"]}
            if adapter is None:
                record["mysql"] = {"statements": sql["statements"]}
        except ValueError as exc:
            issues["order"] = str(exc)
            issues.setdefault("mysql", str(exc))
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
                for key in ALL_LAYERS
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
def driver(command):
    """Run a trusted line-oriented test driver, never via a shell."""
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE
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
            proc.stdin.write((json.dumps(request, allow_nan=False) + "\n").encode())
            proc.stdin.flush()
            try:
                line = replies.get(timeout=90)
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


def record_cases(cases, command, database, variants=()):
    """Collect cases in input order, from explicit, trusted process pairs."""
    if not isinstance(cases, dict) or not cases:
        raise ValueError("expected a map of named requests")
    for spec in cases.values():
        if (
            not isinstance(spec, dict)
            or not isinstance(spec.get("method"), str)
            or not spec["method"]
            or not isinstance(spec.get("path"), str)
            or not spec["path"].startswith("/")
            or spec["path"].startswith("//")
            or (variants and spec["method"] != "GET")
        ):
            raise ValueError("expected local paths and GET-only source trials")
    commands = [
        (shlex.split(app), shlex.split(db))
        for app, db in [(command, database), *variants]
    ]
    if any(not app or not db for app, db in commands):
        raise ValueError("expected driver and MySQL commands")

    with ExitStack() as stack:
        targets = [
            (stack.enter_context(driver(app)), mysql_reader(db)) for app, db in commands
        ]
        result = {}
        primary, *others = targets
        for name, spec in cases.items():
            sample = observe(spec, *primary)
            if others:
                repeat = observe(spec, *primary)
                trials = [
                    (observe(spec, *target), observe(spec, *target))
                    for target in others
                ]
                result[name] = with_sources(sample, repeat, trials)
            else:
                result[name] = sample.record()
        return result
