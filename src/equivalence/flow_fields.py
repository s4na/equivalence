"""Trace field names, JSON pointers and labels shared by capture and comparison."""

import re

from .observation_json import observation_key

LAYERS = ("params", "redis", "search", "mysql", "assembly", "links", "http")
EVIDENCE = ("state", "order", "timeline", "jobs", "sources", "delivery")
ALL_LAYERS = LAYERS + EVIDENCE + ("races",)


def changes(a, b, path=""):
    """Return JSON pointers. Preserve order, absence, nulls and JSON scalar types."""
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(a.keys() | b.keys()):
            token = key.replace("~", "~0").replace("/", "~1")
            child = f"{path}/{token}"
            if key not in a or key not in b:
                yield child
            else:
                yield from changes(a[key], b[key], child)
    elif isinstance(a, list) and isinstance(b, list):
        for index in range(max(len(a), len(b))):
            child = f"{path}/{index}"
            if index >= min(len(a), len(b)):
                yield child
            else:
                yield from changes(a[index], b[index], child)
    elif observation_key(a) != observation_key(b):
        yield path


def valid_digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def call_labels(mysql, services):
    """Keep the names needed for ordinal lookup, without copying service results."""
    if not isinstance(mysql, dict):
        return None
    labels = {"mysql": mysql.get("statements")}
    for service, key in (("redis", "command"), ("search", "path")):
        if service not in services:
            continue
        data = services[service]
        if not isinstance(data, dict) or not isinstance(data.get("calls"), list):
            return None
        labels[service] = [
            c.get(key) if isinstance(c, dict) else None for c in data["calls"]
        ]
    return labels


def timeline_calls(capture):
    if capture.get("projection") == "adapter":
        return capture.get("timeline_calls")
    return call_labels(capture.get("mysql"), capture)
