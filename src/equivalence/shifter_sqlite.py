"""Describe the SQLite portion of a verified Shifter plan without opening a DB."""

import re

import sqlglot
from sqlglot import ErrorLevel, exp
from sqlglot.errors import SqlglotError

from .model import Unsupported, require


def _statement(sql, arguments, *, write):
    require(
        isinstance(sql, str)
        and 0 < len(sql) <= 16384
        and re.match(r"\s*(?:SELECT|INSERT|UPDATE|DELETE)\b", sql, re.IGNORECASE)
        and isinstance(arguments, list),
        "missing or oversized SQLite statement",
    )
    try:
        parsed = sqlglot.parse(sql, read="sqlite", error_level=ErrorLevel.IMMEDIATE)
    except SqlglotError as exc:
        raise Unsupported("unrecognized SQLite statement") from exc
    expected = (exp.Insert, exp.Update, exp.Delete) if write else (exp.Select,)
    require(
        len(parsed) == 1
        and isinstance(parsed[0], expected)
        and sum(1 for _ in parsed[0].find_all(exp.Placeholder)) == len(arguments),
        "unsupported SQLite operation or parameter count",
    )
    return parsed[0].key


def http_status(code):
    require(type(code) is int and 200 <= code <= 599, "invalid generated HTTP status")
    return code


def _error(reply):
    require(isinstance(reply, dict), "missing SQLite error response")
    code = http_status(reply.get("status"))
    require(code >= 400, "invalid SQLite error status")
    return code


def _command(command):
    require(isinstance(command, dict), "missing SQLite command")
    bindings = command.get("bindings")
    operation = _statement(command.get("sql"), bindings, write=True)
    require(
        all(
            isinstance(arg, dict)
            and set(arg) in ({"path"}, {"field"})
            and isinstance(arg.get("field", arg.get("path")), str)
            for arg in bindings
        ),
        "unsupported SQLite bindings",
    )
    fields = sum("field" in arg for arg in bindings)
    info = {
        "operation": operation,
        "path_bindings": len(bindings) - fields,
        "json_bindings": fields,
        "failure_status": _error(command.get("failure")),
    }
    if "zero_rows" in command:
        info["zero_rows_status"] = _error(command["zero_rows"])
    if fields or "input" in command:
        body = command.get("input")
        require(
            isinstance(body, dict)
            and isinstance(body.get("fields"), list)
            and body["fields"]
            and type(body.get("strict", False)) is bool,
            "missing JSON input declaration",
        )
        names = {
            field["name"]
            for field in body["fields"]
            if isinstance(field, dict) and isinstance(field.get("name"), str)
        }
        require(
            len(names) == len(body["fields"])
            and all(arg["field"] in names for arg in bindings if "field" in arg),
            "unbound JSON input",
        )
        info["strict_json"] = body.get("strict", False)
        info["invalid_json_status"] = _error(body.get("failure"))
    return info


def describe(endpoint):
    """Return operation and HTTP metadata, never SQL, parameter or table names."""
    kind = endpoint["kind"]
    if kind == "exec":
        return _command(endpoint.get("exec"))
    if kind == "write":
        record = endpoint.get("write")
        require(
            isinstance(record, dict)
            and record.get("action") in ("create", "update", "destroy")
            and isinstance(record.get("table"), str)
            and record["table"],
            "missing SQLite record operation",
        )
        verbs = {"create": "insert", "update": "update", "destroy": "delete"}
        return {"operation": verbs[record["action"]]}
    if kind in ("list", "one"):
        args = endpoint.get("args", [])
        operation = _statement(endpoint.get("sql"), args, write=False)
        info = {"operation": operation, "path_bindings": len(args)}
        if kind == "one":
            info["missing_status"] = http_status(endpoint.get("missing_status"))
        if "failure_status" in endpoint:
            info["failure_status"] = http_status(endpoint["failure_status"])
        return info
    return None
