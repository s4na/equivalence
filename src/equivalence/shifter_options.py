"""Validate route options before replaying a trusted Shifter conversion."""

import re

from .model import require
from .observation_json import read_json


def _production(document):
    require(
        "production" not in document or document["production"] is True,
        "invalid production option",
    )
    return "production" in document


def _check_digits(route, rails):
    names = route["digits"]
    path = route.get("path")
    require(
        rails
        and route.get("path_style") in ("rails", "rails-no-format")
        and isinstance(path, str)
        and isinstance(names, list)
        and names,
        "invalid numeric route constraint",
    )
    # Only an entire segment can be numeric, never a prefix or a tail.
    segments = {part[1:] for part in path.split("/") if part.startswith(":")}
    for name in names:
        require(
            isinstance(name, str)
            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
            and name != "format"
            and name in segments,
            "unresolved numeric route constraint",
        )
        segments.remove(name)


def _check_empty_tail(route, rails):
    path = route.get("path")
    require(
        not rails
        and route["empty_tail"] is True
        and route.get("path_style") == "go"
        and isinstance(path, str)
        and re.fullmatch(r"/\*[A-Za-z_][A-Za-z0-9_]*", path)
        and path not in ("/*action", "/*controller")
        and route.get("defaults", {}) == {},
        "invalid optional root tail",
    )


def router_options(router, *, rails):
    """Read production selection and validate constraints in the route table."""
    require(isinstance(router, dict), "invalid route table")
    production = _production(router)
    require(not production or rails, "production requires original Rails input")
    if production:
        require(
            router.get("format") == "shifter-routes-v1"
            and router.get("issues", []) == []
            and router.get("routes"),
            "incomplete production route table",
        )
    routes = router.get("routes", [])
    require(isinstance(routes, list), "invalid route table")
    for route in routes:
        if isinstance(route, dict):
            if "digits" in route:
                _check_digits(route, rails)
            if "empty_tail" in route:
                _check_empty_tail(route, rails)
    return ["--production"] if production else []


def application_options(directory, manifest, *, project):
    """An app may have returned to Rails, but a project has only one step."""
    target = manifest.get("target")
    plan = manifest.get("application", {}) if project else manifest
    require(
        isinstance(plan, dict) and (not project or "production" not in manifest),
        "invalid application options",
    )
    production = _production(plan)
    rails = plan.get("origin") == "rails" and (not project or target == "to-go")
    table = directory / ("shifted/routes.json" if target == "to-go" else "routes.json")
    if project and not production and not table.exists():
        # File-only checks also accept older partial projects without a router.
        return []
    flags = router_options(read_json(table.read_bytes()), rails=rails)
    require(production == bool(flags), "inconsistent production selection")
    return flags
