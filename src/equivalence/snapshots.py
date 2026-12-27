"""HTTP and independently observed row changes, without a SQL probe."""

import re
from copy import deepcopy

from .observation_json import observation_key
from .state import delta, fingerprint

PROFILE = "http+state"
_FIELDS = {
    "profile",
    "request",
    "initial",
    "scope",
    "selection",
    "state",
    "http",
    "issues",
}


def _label(value):
    return isinstance(value, str) and bool(value.strip())


def _columns(scope):
    if not isinstance(scope, dict) or not scope:
        return None
    columns = {}
    for table, names in scope.items():
        if not (
            _label(table)
            and isinstance(names, list)
            and names
            and all(map(_label, names))
        ):
            return None
        columns[table] = frozenset(names)
        if len(columns[table]) != len(names):
            return None
    return columns


def scope(record):
    """Only accept a declared projection, never infer one from the changed rows."""
    request = record.get("request")
    if (
        record.get("profile") != PROFILE
        or not record.keys() <= _FIELDS
        or ("selection" in record and not _label(record["selection"]))
        or not isinstance(request, dict)
        or ("headers" in request and normalized_headers(request["headers"]) is None)
    ):
        return None
    return _columns(record.get("scope"))


def covers(columns, changes):
    """Check a structurally valid delta against the declared projection."""
    return bool(columns) and all(
        table in columns
        and all(
            _label(key)
            and all(
                row is None or row.keys() == columns[table] for row in change.values()
            )
            for key, change in rows.items()
        )
        for table, rows in changes.items()
    )


def evidence(scope, before, after):
    """Build the storage portion of a capture from two complete row projections."""
    columns = _columns(scope)
    for image in (before, after):
        if not (
            columns
            and isinstance(image, dict)
            and image.keys() == columns.keys()
            and all(
                isinstance(rows, dict)
                and all(
                    _label(key)
                    and isinstance(row, dict)
                    and row.keys() == columns[table]
                    for key, row in rows.items()
                )
                for table, rows in image.items()
            )
        ):
            raise ValueError("snapshot does not cover the declared tables and columns")
    return {
        "profile": PROFILE,
        "initial": fingerprint(before),
        "scope": deepcopy(scope),
        "state": deepcopy(delta(before, after)),
    }


def same_start(left, right):
    """An identical digest cannot justify conflicting before-images."""
    return all(
        observation_key(left[table][key]["before"])
        == observation_key(right[table][key]["before"])
        for table in left.keys() & right.keys()
        for key in left[table].keys() & right[table].keys()
    )


def normalized_headers(data):
    if not isinstance(data, dict):
        return None
    result = {}
    for name, value in data.items():
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[!#$%&'*+.^_`|~A-Za-z0-9-]+", name)
            or name.lower() in result
            or not (
                isinstance(value, str)
                or isinstance(value, list)
                and value
                and all(isinstance(v, str) for v in value)
            )
        ):
            return None
        result[name.lower()] = [value] if isinstance(value, str) else value
    return result


def http_changes(left, right, changes):
    # Missing or ambiguous headers must not hide a concrete status or body change.
    paths = []
    for field in ("status", "body"):
        paths.extend(changes(left[field], right[field], "/" + field))
    if "headers" in left or "headers" in right:
        a, b = (normalized_headers(row.get("headers")) for row in (left, right))
        if a is None or b is None:
            return paths, ["missing or ambiguous response headers"]
        paths.extend(changes(a, b, "/headers"))
    return paths, []
