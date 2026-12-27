"""Build comparable observations from request traces and independent snapshots."""

from copy import deepcopy
from dataclasses import dataclass, field

from .bindings import statement_bindings
from .flow_fields import ALL_LAYERS, call_labels, changes
from .model import require
from .observation_json import observation_key
from .sql import analyze
from .state import delta, fingerprint, source_changes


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


def stable_record(first, second, adapter, *, trial=False):
    """Require a repeatable, read-only control before comparing source trials."""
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
        stable_record(baseline, repeat, adapter)
    except ValueError as exc:
        record["issues"]["sources"] = str(exc)
        return record

    gaps = []
    observed = set()
    for index, (one, two) in enumerate(trials, 1):
        try:
            trial = stable_record(one, two, adapter, trial=True)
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
