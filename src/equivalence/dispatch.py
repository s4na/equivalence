"""Corroborate exact dynamic call sites with observed Ruby dispatches."""

import re
from collections import Counter

from .model import require

SIGNALS = frozenset(
    [
        "send",
        "__send__",
        "public_send",
        "define_method",
        "define_singleton_method",
        "method_missing",
        "constantize",
        "safe_constantize",
        "const_get",
    ]
)
_FIELDS = ("file", "line", "signal", "source_sha256")
_TARGET = ("receiver", "target")


def resolved(complete, unique, observations, failures):
    """Evidence for this site only. Other inputs can dispatch elsewhere."""
    return complete and unique and observations > 0 and failures == 0


def _key(row):
    return tuple(row[k] for k in _FIELDS)


def _valid(event):
    return (
        isinstance(event, dict)
        and event.keys() == {*_FIELDS, *_TARGET}
        and isinstance(event.get("file"), str)
        and event["file"].endswith(".rb")
        and not event["file"].startswith("/")
        and ".." not in event["file"].split("/")
        and type(event.get("line")) is int
        and event["line"] > 0
        and isinstance(event.get("signal"), str)
        and event["signal"] in SIGNALS
        and isinstance(event.get("source_sha256"), str)
        and re.fullmatch(r"[a-f0-9]{64}", event["source_sha256"])
        and all(
            isinstance(event.get(k), str)
            and 0 < len(event[k]) <= 512
            and event[k].isprintable()
            and event[k].strip()
            for k in _TARGET
        )
    )


def complete_dispatch(stream):
    return (
        isinstance(stream, dict)
        and stream.get("complete") is True
        and stream.get("gaps") == []
        and isinstance(stream.get("events"), list)
        and len(stream["events"]) <= 4096
        and all(_valid(event) for event in stream["events"])
    )


def _streams(data):
    """Accept only recognized report envelopes. Do not search payload data."""
    require(isinstance(data, dict), "expected a Rails dispatch report")
    if "dispatch" in data:
        yield data["dispatch"]
    elif isinstance(data.get("graphs"), dict):
        for graph in data["graphs"].values():
            yield graph.get("dispatch") if isinstance(graph, dict) else None
    elif isinstance(data.get("endpoints"), list):
        for row in data["endpoints"]:
            pair = row.get("execution") if isinstance(row, dict) else None
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or not isinstance(pair[0], dict)
            ):
                yield None
            else:
                yield pair[0].get("dispatch")
    else:
        for record in data.values():
            traces = record.get("rails") if isinstance(record, dict) else None
            if not traces or not isinstance(traces, dict):
                yield None
                continue
            for trace in traces.values():
                yield trace.get("dispatch") if isinstance(trace, dict) else None


def reconcile_dispatch(report, data):
    """Retain unresolved gaps and every distinct target, even for multiple requests."""
    sites = Counter(_key(site) for site in report["dynamic_sites"])
    unique = Counter(key[:2] for key in sites.elements())
    counts = Counter()
    issues = set()
    streams = list(_streams(data))
    if not streams:
        issues.add("missing dispatch traces")
    seen = Counter()
    for stream in streams:
        if not complete_dispatch(stream):
            issues.add("incomplete dispatch trace")
            continue
        for event in stream["events"]:
            key = _key(event)
            if key not in sites:
                issues.add("unmatched or stale dispatch evidence")
                continue
            seen[key] += 1
            counts[(*key, event["receiver"], event["target"])] += 1

    confirmed = {
        key
        for key in sites
        if resolved(bool(streams), unique[key[:2]] == 1, seen[key], len(issues))
    }
    gaps = [
        gap
        for gap in report["gaps"]
        if "source_sha256" not in gap or _key(gap) not in confirmed
    ]
    gaps.extend({"reason": issue} for issue in sorted(issues))
    return {
        **report,
        "gaps": gaps,
        "dispatch": {
            "total": sites.total(),
            "observed": len(confirmed),
            "unresolved": sites.total() - len(confirmed),
            "targets": [
                {**dict(zip((*_FIELDS, *_TARGET), key, strict=True)), "count": value}
                for key, value in sorted(counts.items())
            ],
            "gaps": sorted(issues),
        },
    }
