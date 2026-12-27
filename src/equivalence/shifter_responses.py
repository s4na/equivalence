"""Check special response contracts without executing redirects or reading a clock."""

import re

from .model import require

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
    fields = endpoint.get("json_object")
    require(
        origin == "go"
        and set(endpoint) == _COMMON | {"content_type", "json_object"}
        and endpoint["status"] not in (204, 205, 304)
        and isinstance(content, str)
        and content
        and not any(c in content for c in "\r\n\x00")
        and isinstance(fields, list)
        and fields,
        "incomplete Go JSON response",
    )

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


def validate_response(endpoint, origin):
    """Called after matching the endpoint to a route in the verified plan."""
    http_status(endpoint.get("status"))
    kind = endpoint.get("kind")
    if kind == "rails_redirect":
        _redirect(endpoint, origin)
    elif kind == "go_json_object":
        _go_object(endpoint, origin)
    else:
        require(
            kind
            in ("list", "one", "write", "exec", "json", "empty", "text", "rails_health")
            and "json_object" not in endpoint,
            "unsupported response kind",
        )
