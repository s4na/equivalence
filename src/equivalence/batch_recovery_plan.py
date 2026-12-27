"""Check batch recovery plans, committed keys and independently observed row values."""

import json

from .batches import descriptor
from .model import require
from .observation_json import observation_key


def valid_key(value):
    return type(value) is int or isinstance(value, str) and bool(value)


def _index(key):
    return json.dumps([key], separators=(",", ":"))


def validate(spec):
    require(
        isinstance(spec, dict)
        and spec.keys() - {"crash"} == {"batch", "table", "keys", "set", "stop_after"}
        and type(spec.get("crash", False)) is bool
        and descriptor(spec["batch"])
        and isinstance(spec["table"], str)
        and spec["table"]
        and isinstance(spec["set"], dict)
        and spec["set"]
        and isinstance(spec["keys"], list)
        and all(valid_key(key) for key in spec["keys"])
        and len(set(spec["keys"])) == len(spec["keys"]) <= 10_000
        and type(spec["stop_after"]) is int
        and 0 < spec["stop_after"] < len(spec["keys"]),
        "expected batch, table, distinct keys, final column values and an interior stop_after",
    )


def satisfied(row, fields):
    return isinstance(row, dict) and all(
        key in row and observation_key(row[key]) == observation_key(value)
        for key, value in fields.items()
    )


def pending(spec, snapshot):
    table = snapshot.get(spec["table"], {})
    for key in spec["keys"]:
        row = table.get(_index(key))
        if (
            not row
            or not spec["set"].keys() <= row.keys()
            or satisfied(row, spec["set"])
        ):
            return False
    return True


def committed_ids(result):
    """Preserve duplicates so the delivery check can detect repeated work."""
    pages = result.get("pages") if isinstance(result, dict) else None
    if not (
        isinstance(pages, list)
        and all(
            isinstance(page, list) and page and all(valid_key(key) for key in page)
            for page in pages
        )
        and sum(map(len, pages)) <= 10_000
    ):
        raise ValueError("missing committed pages")
    return [key for page in pages for key in page]


def changes_match(ids, rows, fields):
    """Each independently observed change must have the requested final values."""
    return rows.keys() == {_index(key) for key in ids} and all(
        satisfied(change["after"], fields) for change in rows.values()
    )


def finished(spec, current):
    return all(
        satisfied(current[spec["table"]].get(_index(key)), spec["set"])
        for key in spec["keys"]
    )
