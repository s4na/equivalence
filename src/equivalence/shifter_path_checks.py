"""Check how a Go handler reads path integers for SQLite or a JSON calculation."""

from collections import defaultdict

from .model import require


def _status(error):
    require(
        isinstance(error, dict)
        and set(error) <= {"status", "message"}
        and type(error.get("status")) is int
        and 400 <= error["status"] <= 599
        and isinstance(error.get("message", ""), str),
        "invalid path error response",
    )
    return error["status"]


def _positions(endpoint):
    """Preserve repeated integer bindings. A raw string is a separate argument."""
    args = endpoint.get("args", [])
    require(isinstance(args, list), "invalid read arguments")
    positions = defaultdict(list)
    for index, arg in enumerate(args, 1):
        require(isinstance(arg, dict), "invalid read argument")
        if arg.get("kind") == "go_int64":
            name = arg.get("name")
            require(
                set(arg) == {"kind", "name"} and isinstance(name, str) and name,
                "invalid integer binding",
            )
            positions[name].append(index)
        elif "path_checks" in endpoint:
            require(
                set(arg) == {"kind", "name"}
                and arg["kind"] == "string"
                and isinstance(arg["name"], str)
                and arg["name"],
                "unsupported argument alongside integer checks",
            )
    return positions


def _calculation_input(endpoint, origin):
    """ParseInt bounds the input width but always returns int64."""
    route = endpoint.get("route")
    checks = endpoint.get("path_checks")
    require(
        origin == "go"
        and isinstance(route, dict)
        and route.get("method") == "GET"
        and isinstance(route.get("path"), str)
        and isinstance(checks, list)
        and len(checks) == 1,
        "expected one checked integer on a Go GET route",
    )
    check = checks[0]
    require(
        isinstance(check, dict)
        and set(check) == {"name", "failure", "bits"}
        and isinstance(check["name"], str)
        and check["name"]
        and type(check["bits"]) is int
        and check["bits"] in (8, 16, 32, 64),
        "invalid calculation path check",
    )
    parts = route["path"].split("/")
    capture = ":" + check["name"]
    require(parts.count(capture) == 1, "unresolved calculation path parameter")
    return {
        "segment": parts.index(capture),
        "kind": "go_int64",
        "bits": check["bits"],
        "invalid_status": _status(check["failure"]),
    }


def path_checks(endpoint, origin):
    """Return only positions, conversion metadata and failure statuses."""
    if endpoint.get("kind") == "go_calculation":
        return [_calculation_input(endpoint, origin)]
    positions = _positions(endpoint)
    if "path_checks" not in endpoint:
        require(not positions, "missing path checks")
        return []
    checks = endpoint["path_checks"]
    route = endpoint.get("route")
    require(
        origin == "go"
        and endpoint["kind"] in ("one", "list")
        and isinstance(route, dict)
        and isinstance(route.get("path"), str)
        and isinstance(checks, list)
        and checks
        and len(checks) == len(positions),
        "incomplete or unsupported path checks",
    )
    parts = route["path"].split("/")[1:]
    segments = {part[1:]: i for i, part in enumerate(parts, 1) if part.startswith(":")}
    captures = segments.keys() | {part[1:] for part in parts if part.startswith("*")}
    require(
        all(arg["name"] in captures for arg in endpoint["args"]),
        "missing path segment for a read argument",
    )
    result = []
    for check in checks:
        require(
            isinstance(check, dict)
            and set(check) == {"name", "failure"}
            and isinstance(check["name"], str)
            and check["name"] in segments
            and check["name"] in positions,
            "unresolved or repeated path check",
        )
        name = check["name"]
        result.append(
            {
                "segment": segments[name],
                "kind": "go_int64",
                "invalid_status": _status(check["failure"]),
                "bindings": positions.pop(name),
            }
        )
    return result
