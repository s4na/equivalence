"""Check special response contracts without executing redirects or reading a clock."""

import re

from .model import require
from .shifter_calculation import validate_calculation
from .shifter_path_checks import path_checks

_REDIRECT = re.compile(
    r"redirect:(301|302|303|307|308):(?:/[A-Za-z0-9_~-]+)+(?:/(:[a-zA-Z_][a-zA-Z0-9_]*))?"
)
_COMMON = {"kind", "route", "status"}


def http_status(code):
    require(type(code) is int and 200 <= code <= 599, "invalid generated HTTP status")
    return code


def _redirect(endpoint, origin):
    route = endpoint["route"]
    target = _REDIRECT.fullmatch(route["target"])
    require(
        origin == "rails"
        and set(endpoint) == _COMMON
        and route.get("method") == "GET"
        and route.get("action", "") == ""
        and route.get("path_style") in ("rails", "rails-no-format")
        and target
        and str(endpoint["status"]) == target[1]
        and (not target[2] or target[2] in route["path"].split("/")),
        "unsupported Rails redirect",
    )


def _go_object(endpoint, origin):
    content = endpoint.get("content_type")
    calculated = endpoint["kind"] == "go_calculation"
    payload = {"calculation", "path_checks"} if calculated else {"json_object"}
    require(
        origin == "go"
        and set(endpoint) == _COMMON | {"content_type"} | payload
        and endpoint["status"] not in (204, 205, 304)
        and isinstance(content, str)
        and content
        and not any(c in content for c in "\r\n\x00"),
        "incomplete Go JSON response",
    )
    if calculated:
        path_checks(endpoint, origin)
        validate_calculation(endpoint["calculation"])
        return

    fields = endpoint["json_object"]
    require(isinstance(fields, list) and fields, "missing Go JSON fields")
    names = set()
    clock = False
    for field in fields:
        require(isinstance(field, dict), "invalid Go JSON field")
        name = field.get("name")
        require(
            isinstance(name, str)
            and re.fullmatch(r"[A-Za-z0-9_.-]+", name)
            and name != "-"
            and name not in names,
            "missing or duplicate Go JSON field",
        )
        names.add(name)
        if "utc" in field:
            require(
                set(field) == {"name", "utc"} and field["utc"] is True and not clock,
                "invalid Go clock field",
            )
            clock = True
        else:
            require(
                set(field) == {"name", "literal"}
                and type(field["literal"]) in (int, bool, str),
                "invalid Go JSON literal",
            )


def _presence(endpoint, origin, write):
    """Only conditional saves return 422 when a required text column is blank."""
    action = write.get("action")
    method = endpoint["route"].get("method")
    status = endpoint["status"]
    names = write["required_strings"]
    fields = endpoint.get("fields")
    require(
        origin == "rails"
        and endpoint.get("kind") == "write"
        and write.get("record") is True
        and (
            (action == "create" and method == "POST" and status == 201)
            or (action == "update" and method in ("PATCH", "PUT") and status == 200)
        )
        and isinstance(names, list)
        and names
        and all(isinstance(name, str) for name in names)
        and len(set(names)) == len(names)
        and isinstance(fields, list),
        "invalid Rails presence validation",
    )
    columns = {}
    for field in fields:
        require(isinstance(field, dict), "invalid Rails column")
        name = field.get("name")
        require(
            isinstance(name, str)
            and re.fullmatch(r"[a-z_][a-z_0-9]*", name)
            and name not in columns
            and field.get("kind") in ("string", "integer", "boolean", "float"),
            "invalid or duplicate Rails column",
        )
        columns[name] = field["kind"]
    require(
        all(columns.get(name) == "string" for name in names),
        "unresolved Rails presence validation",
    )


def validate_response(endpoint, origin):
    """Called after matching the endpoint to a route in the verified plan."""
    http_status(endpoint.get("status"))
    kind = endpoint.get("kind")
    write = endpoint.get("write")
    require("required_strings" not in endpoint, "misplaced Rails presence validation")
    if isinstance(write, dict) and "required_strings" in write:
        _presence(endpoint, origin, write)
    if kind == "rails_redirect":
        _redirect(endpoint, origin)
    elif kind in ("go_json_object", "go_calculation"):
        _go_object(endpoint, origin)
    else:
        require(
            kind
            in ("list", "one", "write", "exec", "json", "empty", "text", "rails_health")
            and "json_object" not in endpoint
            and "calculation" not in endpoint,
            "unsupported response kind",
        )
