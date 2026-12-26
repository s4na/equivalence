"""Evaluate static source candidates independently of runtime observations."""

import json
import os
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from .accuracy import _summary
from .model import require
from .rails_report import source_report
from .rails_work import rails_work


def _prism(sources, gaps):
    """Only the packaged parser runs. Application code is passed as data."""
    if not sources:
        return {}
    script = Path(__file__).resolve().parent / "native/statuses.rb"
    try:
        with TemporaryDirectory() as cwd:
            result = subprocess.run(
                ["ruby", "--disable-gems", str(script)],
                env={"PATH": os.environ.get("PATH", os.defpath)},
                cwd=cwd,
                input=json.dumps(sources),
                capture_output=True,
                timeout=20,
                check=True,
                text=True,
            )
        files = dict(json.loads(line) for line in result.stdout.splitlines())
        if files.keys() != sources.keys():
            raise ValueError
    except (OSError, ValueError, subprocess.SubprocessError):
        gaps.append(
            {"reason": "status and implicit call scans require Ruby with Prism"}
        )
        return {}
    for path, methods in files.items():
        if methods is None:
            gaps.append({"file": path, "reason": "Prism syntax error"})
        elif path.startswith("app/controllers/"):
            seen = set()
            for method in methods:
                action = method["action"]
                site = {"file": path, "line": method["line"]}
                if action in seen:
                    gaps.append({**site, "reason": "ambiguous controller method"})
                seen.add(action)
                if any(c["status"] is None for c in method["calls"]):
                    gaps.append({**site, "reason": "unresolved response status"})
    return files


def audit_rails(root, endpoints=(), wrappers=(), environment="production"):
    """Invoking the analyzers never requires the labels."""
    sources = {}
    report = rails_work(root, environment, prism_sources=sources)
    scans = _prism(sources, report["gaps"])
    report["statuses"] = {
        name: methods
        for name, methods in scans.items()
        if name.startswith("app/controllers/")
    }
    for job in report["jobs"]:
        method = next(
            (
                m
                for m in scans.get(job["file"]) or ()
                if (m["line"], m["column"]) == (job["line"], job["column"])
            ),
            None,
        )
        job["implicit_calls_scanned"] = method is not None
        if method:
            job["calls"].extend(
                dict(call, file=job["file"], implicit=True) for call in method["calls"]
            )
        elif scans.get(job["file"]) is not None:
            report["gaps"].append(
                {
                    "file": job["file"],
                    "line": job["line"],
                    "reason": "unmatched job method",
                }
            )
    report["endpoints"] = {}
    if endpoints:
        require(len(set(endpoints)) == len(endpoints), "duplicate endpoint")
        traces = source_report(root, endpoints, wrappers)
        report["endpoints"] = dict(zip(endpoints, traces["endpoints"], strict=True))
    report["scope"] = (
        "Static candidates only. Presence does not establish execution. "
        "Absence in a partial trace does not prove a behavior is impossible."
    )
    return report


# Facts use exact tuples. A shorter key is a separate question, such as
# whether *any* job is enqueued at a source location.
_SHAPES = {
    "input": ("ss",),
    "query": ("sss",),
    "output": ("ss",),
    "path": ("sss",),
    "status": ("ssss",),
    "jobs": ("s",),
    "calls": ("ss",),
    "enqueues": ("si", "sis"),
    "batches": ("s", "sisb"),
    "definitions": ("s", "ssi"),
}


def _validate(label):
    require(
        isinstance(label, dict) and label.keys() == {"group", "fact", "expected"},
        "expected group, fact and expected",
    )
    group, fact = label["group"], label["fact"]
    types = {str: "s", int: "i", bool: "b"}
    require(
        isinstance(group, str)
        and isinstance(fact, list)
        and "".join(types.get(type(x), "?") for x in fact) in _SHAPES.get(group, ())
        and all(type(x) is not int or x > 0 for x in fact)
        and type(label["expected"]) is bool,
        "invalid source fact or label",
    )
    return group, tuple(fact)


class Candidates:
    """Index the observations once. Unsupported scopes abstain on negative claims."""

    def __init__(self, report):
        self.facts = defaultdict(set)
        self.observed = set()
        self.missing = set()
        self.files = set(report["files"])
        if "jobs" in report.get("incomplete_folders", ()):
            self.missing.add(("jobs",))
        for endpoint, row in report["endpoints"].items():
            if not row["route"] or not row["nodes"]:
                continue
            self.observed.add(("endpoint", endpoint))
            for node in row["nodes"]:
                if node["kind"] == "input":
                    self.facts["input"].add((endpoint, node["label"]))
            for q in row["queries"]:
                self.facts["query"].add((endpoint, q["model"], q["operation"]))
            for out in row["outputs"]:
                self.facts["output"].add((endpoint, out["field"]))
                for key in out["paths"]:
                    self.facts["path"].add((endpoint, key, out["field"]))
        for file, methods in report["statuses"].items():
            for method in methods or ():
                scope = ("status", file, method["action"])
                if scope in self.observed:
                    self.missing.add(scope)
                self.observed.add(scope)
                for call in method["calls"]:
                    key = (file, method["action"], call["method"])
                    if call["status"] is None:
                        self.missing.add(("status", *key))
                    else:
                        self.facts["status"].add((*key, call["status"]))
        for job in report["jobs"]:
            self.facts["jobs"].add((job["target"],))
            if not job.get("implicit_calls_scanned", True):
                self.missing.add(("calls", job["target"]))
            for call in job["calls"]:
                self.facts["calls"].add((job["target"], call["method"]))
        for site in report["enqueues"]:
            location = (site["file"], site["line"])
            self.facts["enqueues"].update((location, (*location, site["target"])))
        for gap in report["gaps"]:
            if "job" in gap:
                self.missing.add(("jobs", gap["job"]))
            if "batch" in gap:
                self.missing.add(("batches", gap["batch"]))
                self.missing.add(("batches",))
            if gap["reason"] == "unresolved enqueue target":
                self.missing.add(("enqueues", gap["file"], gap["line"]))
        for batch in report["batches"]:
            name = batch["name"]
            self.facts["batches"].add((batch["target"],))
            self.facts["batches"].add(
                (name, batch["line"], batch["target"], batch["conditional"])
            )
            if "definition" in batch:
                site = batch["definition"]
                self.facts["definitions"].update(
                    ((name,), (name, site["file"], site["line"]))
                )

    def find(self, group, fact):
        first = fact[0]
        if group in ("input", "output", "query", "path"):
            if ("endpoint", first) not in self.observed:
                return None
        elif group == "status":
            scope = (group, *fact[:2])
            if scope not in self.observed or scope in self.missing:
                return None
            if (group, *fact[:3]) in self.missing and fact not in self.facts[group]:
                return None
        elif group == "calls":
            if (first,) not in self.facts["jobs"]:
                return None
        elif group == "enqueues":
            if first not in self.files or (
                (group, *fact[:2]) in self.missing and fact not in self.facts[group]
            ):
                return None
        elif (
            group == "definitions"
            and (first,) not in self.facts[group]
            or group in ("jobs", "batches")
            and not self.facts[group]
        ):
            return None
        if fact not in self.facts[group] and (
            (group, first) in self.missing
            or len(fact) == 1
            and (group,) in self.missing
        ):
            return None
        return fact in self.facts[group]


def source_accuracy(report, labels):
    """Measure extraction of labeled candidates, even from partial traces."""
    require(
        isinstance(labels, list) and 0 < len(labels) <= 100_000,
        "expected source labels",
    )
    candidates = Candidates(report)
    seen = set()
    overall, groups, mistakes = Counter(), defaultdict(Counter), []
    outcomes = {True: "different", False: "match", None: "unknown"}
    for label in labels:
        group, fact = _validate(label)
        require((group, fact) not in seen, "duplicate source label")
        seen.add((group, fact))
        expected = label["expected"]
        actual = candidates.find(group, fact)
        pair = outcomes[expected], outcomes[actual]
        overall[pair] += 1
        groups[group][pair] += 1
        if actual is not expected:
            mistakes.append({**label, "actual": actual})
    return {
        "overall": _summary(overall),
        "groups": {name: _summary(counts) for name, counts in groups.items()},
        "mistakes": mistakes,
    }
