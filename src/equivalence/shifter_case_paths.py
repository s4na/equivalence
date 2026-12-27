"""Assign plain request paths to a single Shifter registration, without dispatch."""

import re
from collections import defaultdict

from .inventory_patterns import route_pattern
from .model import require
from .shifter_options import router_options

_METHODS = ("GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE")
_FIELDS = {
    "method",
    "path",
    "target",
    "file",
    "line",
    "action",
    "defaults",
    "path_style",
    "digits",
    "extension",
    "extensions",
    "empty_tail",
}
_LIMIT = 4096


def _suffix(route):
    rails = route.get("path_style") == "rails"
    if "extension" not in route and "extensions" not in route:
        return r"(?:\.[^/.]+)?" if rails else ""
    names = route.get("extensions", [route.get("extension")])
    require(
        rails
        and isinstance(names, list)
        and (2 <= len(names) <= 16 if "extensions" in route else len(names) == 1)
        and not ("extension" in route and "extensions" in route)
        and all(
            isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9_]{1,64}", s) for s in names
        )
        and len(set(names)) == len(names),
        "invalid route extension",
    )
    return r"(?:\.(?:" + "|".join(names) + "))?"


def _pattern(route):
    require(
        isinstance(route, dict)
        and route.keys() <= _FIELDS
        and route.get("method") in _METHODS
        and isinstance(route.get("path"), str)
        and len(route["path"]) <= _LIMIT
        and route["path"].isascii()
        and route.get("path_style", "") in ("", "go", "rails", "rails-no-format"),
        "unsupported case route",
    )
    style = route.get("path_style", "")
    rails = style in ("rails", "rails-no-format")
    path = route["path"]
    _, names = route_pattern(route["method"], path, "ruby")
    require(
        not (rails and names.keys() & {"controller", "action"})
        and not (style == "rails" and ("format" in names or path == "/")),
        "unsupported Rails case route",
    )
    router_options({"routes": [route]}, rails=rails)
    digits = set(route.get("digits", []))
    parts = []
    for part in path.split("/"):
        if part.startswith("*"):
            tail = ".*" if route.get("empty_tail") else ".+"
            # An unrestricted glob could swallow a disallowed extension.
            if "extension" in route or "extensions" in route:
                tail = "(.+?)"
            parts.append(tail)
        elif ":" in part:
            prefix, name = part.split(":")
            require(not prefix or rails, "unsupported route prefix")
            # Legacy manifests do not resolve how to treat dots in a capture.
            slot = r"[^/.]+" if rails else r"[^/]+" if style == "go" else r"([^/]+)"
            parts.append(re.escape(prefix) + (r"[0-9]+" if name in digits else slot))
        else:
            parts.append(re.escape(part))
    return re.compile("/".join(parts) + _suffix(route))


def route_matchers(routes):
    by_method = defaultdict(list)
    for ordinal, route in enumerate(routes, 1):
        pattern = _pattern(route)
        by_method[route["method"]].append((ordinal, pattern))
    return by_method


def route_ordinal(matchers, left, right):
    """Never break ties by declaration order or infer a GET from a HEAD."""
    if not isinstance(left, dict) or not isinstance(right, dict):
        return None
    method, path = left.get("method"), left.get("path")
    if (
        method not in _METHODS
        or method != right.get("method")
        or not isinstance(path, str)
        or path != right.get("path")
        or len(path) > _LIMIT
        or not re.fullmatch(r"/[A-Za-z0-9_.~@!+,=/-]*", path)
        or (path != "/" and any(s in ("", ".", "..") for s in path.split("/")[1:]))
    ):
        return None
    found = None
    for ordinal, pattern in matchers.get(method, ()):
        if match := pattern.fullmatch(path):
            # Capturing groups mark segments whose interpretation is uncertain.
            if found is not None or any("." in s for s in match.groups()):
                return None
            found = ordinal
    return found
