"""Identify generated handler candidates without starting either server."""

import subprocess

from .inventory import route_pattern, scan_routes
from .model import Unsupported, require
from .observation_json import observation_key, read_json
from .shifter_bundle import verified_bundle
from .shifter_guards import disabled_statuses
from .shifter_sqlite import describe, http_status

_SCOPE = (
    "Generated handler candidates only. Dispatch and runtime behavior are unobserved."
)
_KINDS = ("list", "one", "write", "exec", "json", "empty", "text", "rails_health")


def _bindings(directory, document):
    language = "go" if document["target"] == "to-go" else "ruby"
    table = "shifted/routes.json" if language == "go" else "routes.json"
    router = read_json((directory / table).read_bytes())
    routes = document.get("routes")
    endpoints = document.get("endpoints")
    require(
        document.get("issues") == []
        and isinstance(routes, list)
        and 0 < len(routes) <= 4096
        and isinstance(endpoints, list)
        and isinstance(router, dict)
        and router.get("format") == "shifter-routes-v1"
        and isinstance(router.get("routes"), list)
        and len(router["routes"]) == len(routes) == len(endpoints),
        "incomplete generated routes",
    )
    bindings = {}
    for i, (source, entry, endpoint) in enumerate(
        zip(routes, router["routes"], endpoints, strict=True)
    ):
        handler = f"endpoint{i}"
        require(
            isinstance(source, dict)
            and isinstance(source.get("method"), str)
            and isinstance(source.get("path"), str)
            and isinstance(source.get("target"), str)
            and source["target"]
            and isinstance(endpoint, dict)
            and endpoint.get("kind") in _KINDS
            and observation_key(source) == observation_key(endpoint.get("route"))
            and observation_key(entry)
            == observation_key({**source, "target": handler}),
            "unresolved generated binding",
        )
        key, _ = route_pattern(source["method"], source["path"], "ruby")
        require(key not in bindings, "ambiguous generated route")
        bindings[key] = (handler, endpoint)

    keys, stats = scan_routes(directory)
    require(
        language == stats["language"]
        and not any(
            stats[key] for key in ("unsupported", "duplicates", "syntax_errors")
        )
        and keys == bindings.keys(),
        "generated source and routes disagree",
    )
    return bindings


def _plan(directory, doc):
    bindings = _bindings(directory, doc)
    disabled = disabled_statuses(directory, doc["target"], bindings)
    rows = []
    for pattern, (handler, endpoint) in bindings.items():
        row = {
            "pattern": pattern,
            "handler": handler,
            "kind": endpoint["kind"],
            "status": http_status(endpoint.get("status")),
        }
        sqlite = describe(endpoint)
        if sqlite is not None:
            if handler in disabled:
                sqlite["write_disabled_status"] = disabled[handler]
            row["sqlite"] = sqlite
        rows.append(row)
    return {"target": doc["target"], "routes": rows}


def inspect_shifter(root, executable):
    """Keep uncertainty explicit and never return SQL, source paths or arguments."""
    report = {"version": 1, "scope": _SCOPE, "result": "unknown", "routes": []}
    try:
        with verified_bundle(root, executable) as (directory, doc):
            return {**report, **_plan(directory, doc), "result": "candidates"}
    except Unsupported as exc:
        return {**report, "reason": str(exc)}
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return {**report, "reason": "unreadable bundle or Shifter verification failure"}
