"""Identify generated handler candidates without starting either server."""

import subprocess

from .inventory import route_pattern, scan_routes
from .model import Unsupported, require
from .observation_json import observation_key, read_json
from .shifter_bundle import verified_bundles
from .shifter_diff import aspects, changes
from .shifter_guards import disabled_statuses
from .shifter_path_checks import path_checks
from .shifter_sqlite import describe, http_status

_SCOPE = "Static plan and handler candidates only. Dispatch and runtime behavior are unobserved."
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


def _plan(directory, doc, source_routes):
    bindings = _bindings(directory, doc)
    if source_routes is not None:
        require(
            source_routes == bindings.keys(), "source and generated route sets differ"
        )
    disabled = disabled_statuses(directory, doc["target"], bindings)
    rows = []
    private = {}
    for pattern, (handler, endpoint) in bindings.items():
        row = {
            "pattern": pattern,
            "handler": handler,
            "kind": endpoint["kind"],
            "status": http_status(endpoint.get("status")),
        }
        checks = path_checks(endpoint, doc["origin"])
        if checks:
            row["path_checks"] = checks
        sqlite = describe(endpoint, origin=doc["origin"])
        if sqlite is not None:
            if handler in disabled:
                sqlite["write_disabled_status"] = disabled[handler]
            row["sqlite"] = sqlite
        rows.append(row)
        private[pattern] = aspects(handler, endpoint, doc["origin"])
    return {"target": doc["target"], "routes": rows}, private


def inspect_shifter(root, executable, *, against=None, source=None, ruby=None):
    """Keep uncertainty explicit and never return SQL, source paths or arguments."""
    report = {"version": 1, "scope": _SCOPE, "result": "unknown", "routes": []}
    try:
        roots = [root] if against is None else [root, against]
        with verified_bundles(roots, executable, source=source, ruby=ruby) as snapshots:
            first, left = _plan(*snapshots[0])
            result = {**report, **first, "result": "candidates"}
            if source is not None:
                result["reproduced_from_source"] = True
            if against is not None:
                second, right = _plan(*snapshots[1])
                result["against"] = second
                result["differences"] = changes(left, right)
                if result["differences"]:
                    result["result"] = "plan_difference"
            return result
    except Unsupported as exc:
        return {**report, "reason": str(exc)}
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return {**report, "reason": "unreadable bundle or Shifter verification failure"}
