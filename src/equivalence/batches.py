"""A standalone batch starts with one named job and has no HTTP envelope."""

from .observation_json import observation_key

PROFILE = "mysql+batch"


def descriptor(spec):
    return (
        isinstance(spec, dict)
        and spec.keys() == {"kind", "args"}
        and isinstance(spec["kind"], str)
        and bool(spec["kind"].strip())
        and isinstance(spec["args"], (dict, list))
    )


def summaries(events):
    """Keep job boundaries in jobs, and expose the usual cross-run layers."""
    statements, effects = [], []
    for index, event in enumerate(events):
        statements.extend(event["mysql"]["statements"])
        for effect in event["mysql"]["effects"]:
            if not isinstance(effect, dict) or "job" in effect:
                raise ValueError("invalid job effect")
            effects.append({"job": index, **effect})
    result = {"mysql": {"statements": statements}, "order": {"events": effects}}
    for layer, field in (
        ("redis", "calls"),
        ("search", "calls"),
        ("timeline", "events"),
    ):
        if any(layer in event for event in events):
            items = []
            for event in events:
                data = event.get(layer)
                if not isinstance(data, dict) or not isinstance(data.get(field), list):
                    raise TypeError("incomplete job service evidence")
                if field == "calls":
                    label = "command" if layer == "redis" else "path"
                    if not all(
                        isinstance(call, dict)
                        and isinstance(call.get(label), str)
                        and call[label].strip()
                        for call in data[field]
                    ):
                        raise ValueError("invalid job service call")
                items.extend(data[field])
            result[layer] = {field: items}
    return result


def _net_state(events):
    """Fold per-job changes, including writes that a later job reverses."""
    rows = {}
    for event in events:
        for table, updates in event["state"].items():
            if not isinstance(updates, dict) or not updates:
                raise ValueError("missing batch row changes")
            for key, change in updates.items():
                if not isinstance(change, dict) or change.keys() != {"before", "after"}:
                    raise ValueError("invalid batch row change")
                old, new = change["before"], change["after"]
                if not all(row is None or isinstance(row, dict) for row in (old, new)):
                    raise ValueError("invalid batch row")
                if observation_key(old) == observation_key(new):
                    raise ValueError("expected changed row")
                initial, latest = rows.get((table, key), (old, old))
                if observation_key(old) != observation_key(latest):
                    raise ValueError("discontinuous batch state")
                rows[table, key] = initial, new
    net = {}
    for (table, key), (old, new) in rows.items():
        if observation_key(old) != observation_key(new):
            net.setdefault(table, {})[key] = {"before": old, "after": new}
    return net


def consistent(capture):
    """Validate root identity and derived layers after checking individual jobs."""
    spec, jobs = capture.get("batch"), capture["jobs"]
    events = jobs["events"]
    if not descriptor(spec) or not events or jobs["foreground"]:
        return False
    root = events[0]
    parents = [job["parent"] for job in events[1:]]
    if (
        root["kind"] != spec["kind"]
        or observation_key(root["args"]) != observation_key(spec["args"])
        or None in parents
        or parents != sorted(parents)
        or any("projection" in job or job.get("issues", {}) != {} for job in events)
    ):
        return False
    try:
        expected = summaries(events)
        expected["state"] = _net_state(events)
    except (ValueError, TypeError):
        return False
    return all(
        observation_key(expected.get(name)) == observation_key(capture.get(name))
        for name in ("mysql", "order", "redis", "search", "timeline", "state")
    )
