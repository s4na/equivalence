"""Normalize literal endpoint labels and retain the positions of path parameters."""

import re

from .model import require


def route_key(method, path, language=None):
    require(bool(re.fullmatch(r"[A-Z]+", method)), "invalid method")
    parts = path.split("/")
    require(parts[0] == "" and len(parts) > 1, "expected absolute path")
    names = {}
    for i, part in enumerate(parts[1:], 1):
        match = re.fullmatch(r":([a-zA-Z_]\w*)|\{([a-zA-Z_]\w*)\}", part)
        if match:
            if language:
                require(
                    bool(match[1] if language == "ruby" else match[2]),
                    "unsupported literal segment",
                )
            name = match[1] or match[2]
            require(name not in names, "duplicate path parameter")
            names[name] = f"path{i}"
            parts[i] = ":"
        else:
            require(
                bool(re.fullmatch(r"[\w.-]+", part))
                and part not in (".", "..")
                or path == "/",
                "unsupported path",
            )
    return method + " " + "/".join(parts), names


def parse_endpoint(value):
    parts = value.strip().split()
    require(len(parts) in (1, 2), "expected METHOD /path")
    return route_key(parts[0].upper() if len(parts) == 2 else "GET", parts[-1])[0]
