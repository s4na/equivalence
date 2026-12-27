"""Compare verified plan values privately and report only fixed change labels."""

from .model import require
from .observation_json import observation_key


def _take(values, *keys):
    return {name: values.pop(name) for name in keys if name in values}


def aspects(handler, endpoint, origin):
    """Keep literal values, JSON types, argument order and every behavior field."""
    spec = endpoint.copy()
    route = spec.pop("route").copy()
    command = spec.pop("exec", {})
    record = spec.pop("write", {})
    require(
        isinstance(command, dict) and isinstance(record, dict), "invalid write plan"
    )
    command, record = command.copy(), record.copy()
    fields = record.pop("filter", {})
    require(isinstance(fields, dict), "invalid input filter")
    fields = fields.copy()

    response = _take(
        spec, "status", "body", "content_type", "json_object", "calculation"
    )
    # A redirect stores its destination in the slot normally used for a symbol.
    if spec["kind"] == "rails_redirect":
        response["redirect"] = route["target"]
    # Source locations and original symbol names may move between builds.
    _take(route, "file", "line", "target")
    _take(fields, "file", "line", "column", "name", "method")
    groups = {
        "route": (handler, origin, route),
        "kind": spec.pop("kind"),
        "response": response,
        "sqlite_sql": (_take(spec, "sql"), _take(command, "sql")),
        "parent_lookup": _take(spec, "parent_table"),
        "path_checks": _take(spec, "path_checks"),
        "bindings": (_take(spec, "args"), _take(command, "bindings")),
        "columns": _take(spec, "fields"),
        "missing": _take(spec, "missing", "missing_status"),
        "failure": (
            _take(spec, "failure", "failure_status"),
            _take(command, "failure"),
        ),
        "zero_rows": _take(command, "zero_rows"),
        "json_input": _take(command, "input"),
        "record": _take(record, "action", "table", "record", "path_key"),
        # All presence rules share the same failure response, regardless of order.
        "validation": sorted(record.pop("required_strings", [])),
        "filter": fields,
    }
    require(not spec and not command and not record, "unsupported endpoint options")
    return {key: observation_key(value) for key, value in groups.items()}


def changes(left, right):
    """Align normalized patterns and compare all aspects of each handler."""
    result = []
    for key in sorted(left.keys() | right.keys()):
        if key not in left:
            labels = ["added"]
        elif key not in right:
            labels = ["removed"]
        else:
            labels = [k for k, value in left[key].items() if value != right[key][k]]
        if labels:
            result.append({"pattern": key, "changed": labels})
    return result
